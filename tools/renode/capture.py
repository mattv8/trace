# IronPython executed inside Renode, not by the host interpreter.
# Renode injects monitor; percent formatting is compatible with its Python 2 runtime.
# ruff: noqa: F821, UP031
from System import Action, Boolean

machine = monitor.Machine
event_count = 0

def on_change(level):
    global event_count
    event_count += 1
    if event_count <= 10000:
        time_ms = machine.ElapsedVirtualTime.TimeElapsed.TotalMilliseconds
        print('TRACE_GPIO %.6f 5 %d' % (time_ms, int(level)))
    elif event_count == 10001:
        print('TRACE_OVERFLOW')

machine['sysbus.gpioPortA'].Connections[5].AddStateChangedHook(Action[Boolean](on_change))
print('TRACE_READY')
