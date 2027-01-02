# ruff: noqa: BLE001, F821, SIM115, UP031
"""Helpers shared by the STM32 Firmware Lab tap and its host tests."""

REVIEWED_GPIOS = tuple(
    list(range(16)) + list(range(16, 27)) + list(range(28, 32))
    + list(range(45, 48)) + list(range(112, 114))
)


def apply_bsrr(odr, bsrr):
    return (odr & ~(bsrr >> 16)) | (bsrr & 0xffff)


def resolve_pin_state(gpio, moder, otyper, pupdr, odr, afrl, afrh):
    pin = gpio % 16
    mode = (moder >> (2 * pin)) & 3
    pull = ("N", "U", "D", "X")[(pupdr >> (2 * pin)) & 3]
    if mode in (0, 3):
        return "Z", pull, "gpio"
    if mode == 1:
        high = (odr >> pin) & 1
        open_drain = (otyper >> pin) & 1
        return ("Z" if high and open_drain else "H" if high else "L"), pull, "gpio"
    af = ((afrl >> (4 * pin)) if pin < 8 else (afrh >> (4 * (pin - 8)))) & 15
    if af == 7 and gpio in (2, 3, 9, 10, 22, 23):
        return "Z", pull, "gpio"
    return "X", pull, "unknown"


def parse_lab_script(text, end_ns):
    pulls = {}
    inputs = []
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "P" and len(parts) == 3:
            gpio, level = map(int, parts[1:])
            if gpio not in REVIEWED_GPIOS or level not in (0, 1):
                raise ValueError("invalid pull")
            pulls[gpio] = level
        elif parts[0] == "I" and len(parts) == 4:
            at_ns, gpio, level = map(int, parts[1:])
            if not 0 <= at_ns < end_ns or gpio not in REVIEWED_GPIOS or level not in (0, 1):
                raise ValueError("invalid input")
            inputs.append((at_ns, gpio, level))
        else:
            raise ValueError("invalid lab script line: %s" % line)
    return pulls, sorted(inputs)


if "monitor" in globals():
    def run():
        import os
        import struct

        import System
        from Antmicro.Renode.Core import IMachine
        from Antmicro.Renode.Peripherals.CPU import CpuAddressHook

        root = os.environ["TRACE_RUN_ROOT"]
        end_ns = int(os.environ["TRACE_END_NS"])
        clock_path = os.environ.get("TRACE_CLOCK_PATH", "")
        repl_path = os.environ["TRACE_REPL_PATH"]
        tap = open(os.path.join(root, "tap.txt"), "wb")
        events = open(os.path.join(root, "lab.events"), "wb")
        uart = open(os.path.join(root, "uart.log"), "wb")
        clock = open(clock_path, "wb") if clock_path else None

        def write(file, text):
            file.write(text.encode("ascii"))

        def update_clock(value):
            if clock:
                tap.flush()
                events.flush()
                uart.flush()
                clock.seek(0)
                clock.write(struct.pack("<Q", value))
                clock.flush()

        update_clock(0)
        flash_path = os.path.join(root, "flash.bin")
        with open(flash_path, "rb") as flash:
            _initial_sp, reset_vector = struct.unpack("<II", flash.read(8))
        monitor.Parse('mach create "trace"')
        monitor.Parse("machine LoadPlatformDescription @%s" % repl_path)
        monitor.Parse("sysbus LoadBinary @%s 0x08000000" % flash_path)
        monitor.Parse("sysbus LoadBinary @%s 0x00000000" % flash_path)
        monitor.Parse("sysbus.cpu VectorTableOffset 0x08000000")
        monitor.Parse("emulation SetAdvanceImmediately true")
        quantum_s = min(0.001, max(0.000001, (end_ns / 1000000000.0) / 20.0))
        monitor.Parse('emulation SetGlobalQuantum "%.6f"' % quantum_s)
        machine = monitor.Machine
        cpu = machine["sysbus.cpu"]
        bus = machine["sysbus"]
        ports = {
            0: machine["sysbus.gpioPortA"],
            1: machine["sysbus.gpioPortB"],
            2: machine["sysbus.gpioPortC"],
            7: machine["sysbus.gpioPortH"],
        }
        reset_pulls = {13: "U", 14: "D", 15: "U", 20: "U"}
        jtag_pulls = {13: 1, 14: 2, 15: 1, 19: 0, 20: 1}
        jtag_reconfigured = set()
        states = {}
        last_ns = [0]
        booted = [False]

        def now_ns():
            cpu.SyncTime()
            last_ns[0] = max(last_ns[0], int(machine.ElapsedVirtualTime.TimeElapsed.Ticks))
            return last_ns[0]

        def reset_pins(at_ns):
            for gpio in REVIEWED_GPIOS:
                state = ("Z", reset_pulls.get(gpio, "N"), "reset")
                if states.get(gpio) != state:
                    write(tap, "P %d %d %s %s %s c\n" % ((at_ns, gpio) + state))
                    states[gpio] = state

        write(tap, "trace-tap 1\n")
        reset_pins(0)
        write(tap, "R 0 f 1 1\n")
        write(events, "trace-lab 1\n")

        def boot_hook(_cpu, _address):
            at_ns = now_ns()
            if at_ns < end_ns and not booted[0]:
                write(events, "B %d\n" % at_ns)
                booted[0] = True

        cpu.AddHook(reset_vector & ~1, CpuAddressHook(boot_hook))

        def write_hook(port_index):
            port = ports[port_index]

            def on_write(value, offset):
                offset = int(offset)
                if offset not in (0, 4, 12, 20, 24, 32, 36):
                    return value
                at_ns = now_ns()
                if at_ns >= end_ns:
                    return value
                registers = {reg: int(port.ReadDoubleWord(reg)) for reg in (0, 4, 12, 20, 32, 36)}
                if offset == 24:
                    registers[20] = apply_bsrr(registers[20], int(value))
                else:
                    registers[offset] = int(value)
                for gpio in REVIEWED_GPIOS:
                    if gpio // 16 != port_index:
                        continue
                    pin = gpio % 16
                    if gpio in jtag_pulls:
                        mode = (registers[0] >> (2 * pin)) & 3
                        pull = (registers[12] >> (2 * pin)) & 3
                        af = (registers[32 if pin < 8 else 36] >> (4 * (pin % 8))) & 15
                        if (mode, pull, af) != (2, jtag_pulls[gpio], 0):
                            jtag_reconfigured.add(gpio)
                    if gpio in jtag_pulls and gpio not in jtag_reconfigured:
                        state = ("Z", reset_pulls.get(gpio, "N"), "reset")
                    else:
                        state = resolve_pin_state(
                            gpio, registers[0], registers[4], registers[12],
                            registers[20], registers[32], registers[36]
                        )
                    if states[gpio] != state:
                        write(tap, "P %d %d %s %s %s c\n" % ((at_ns, gpio) + state))
                        states[gpio] = state
                return value

            return on_write

        for index, port in ports.items():
            hook = System.Func[System.UInt32, System.Int64, System.UInt32](write_hook(index))
            bus.SetHookBeforePeripheralWrite[System.UInt32](port, hook, None)

        def reset_hook(_machine):
            at_ns = max(last_ns[0], int(machine.ElapsedVirtualTime.TimeElapsed.Ticks))
            last_ns[0] = at_ns
            if at_ns < end_ns:
                jtag_reconfigured.clear()
                reset_pins(at_ns)
                write(tap, "R %d f 3 3\n" % at_ns)
                booted[0] = False
            cpu.VectorTableOffset = 0x08000000
            cpu.IsHalted = False
            cpu.AddHook(reset_vector & ~1, CpuAddressHook(boot_hook))
            cpu.ActivateNewHooks()

        machine.MachineReset += System.Action[IMachine](reset_hook)

        def uart_received(value):
            at_ns = now_ns()
            if at_ns < end_ns:
                value = int(value)
                uart.write(struct.pack("B", value))
                write(events, "T %d %d\n" % (at_ns, value))

        machine["sysbus.usart1"].CharReceived += System.Action[System.Byte](uart_received)
        with open(os.path.join(root, "lab.script"), "r") as script:
            pulls, inputs = parse_lab_script(script.read(), end_ns)
        for gpio, level in sorted(pulls.items()):
            ports[gpio // 16].OnGPIO(gpio % 16, bool(level))
            write(events, "I 0 %d %d\n" % (gpio, level))

        current = 0
        for at_ns, gpio, level in inputs + [(end_ns, None, None)]:
            while current < at_ns:
                step = min(at_ns - current, 250000000)
                monitor.Parse('emulation RunFor "%.9f"' % (step / 1000000000.0))
                current = int(machine.ElapsedVirtualTime.TimeElapsed.Ticks)
                update_clock(current)
            if gpio is not None:
                ports[gpio // 16].OnGPIO(gpio % 16, bool(level))
                write(events, "I %d %d %d\n" % (at_ns, gpio, level))
        tap.flush()
        uart.flush()
        write(events, "E %d %d %d\n" % (end_ns, tap.tell(), uart.tell()))
        if clock:
            update_clock(end_ns)
            clock.close()
        tap.close()
        uart.close()
        events.close()
        System.Console.Error.WriteLine("trace-end-ns reached %d" % end_ns)
        System.Environment.Exit(0)

    try:
        run()
    except BaseException as exc:
        import os

        os.write(2, ("stm32_lab_tap error: %s\n" % exc).encode("utf-8"))
        try:
            import System

            System.Environment.Exit(1)
        except ImportError:
            os._exit(1)
