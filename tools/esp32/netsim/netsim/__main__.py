import argparse
import os
import signal
import sys

from netsim import ntp, pki
from netsim.run import run as run_network
from netsim.secrets import EMULATOR_ROOT, ROOT
from netsim.suite import SUITE, load_driver


def main() -> None:
    parser = argparse.ArgumentParser()
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("init")
    ntp_parser = subcommands.add_parser("ntp")
    ntp_parser.add_argument("--silent", action="store_true")
    subcommands.add_parser("standin")
    subcommands.add_parser("selftest")
    subcommands.add_parser("network")
    args = parser.parse_args()
    if args.command == "network":
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        raise SystemExit(run_network())
    if args.command != "init":
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143 if args.command == "selftest" else 0))
    if args.command == "ntp":
        silent = args.silent or os.environ.get("NETSIM_NTP_SILENT") == "1"
        ntp.serve(silent=silent)
        return
    if args.command == "standin":
        load_driver(SUITE, "standin").serve()
        return
    if args.command == "selftest":
        raise SystemExit(load_driver(SUITE, "selftest").run())
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    ssid = os.environ.get("NETSIM_WIFI_SSID", "TraceNet")
    pki.generate(ROOT, ssid, EMULATOR_ROOT, acl_path=SUITE / "acl.conf",
                 device_host=os.environ["NETSIM_DEVICE_HOST"])
    signal.sigwait({signal.SIGTERM})


if __name__ == "__main__":
    main()
