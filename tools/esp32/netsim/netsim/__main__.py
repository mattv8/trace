import argparse
import os
import signal
import sys

from netsim import ntp, pki, selftest, standin
from netsim.secrets import ROOT


def main() -> None:
    parser = argparse.ArgumentParser()
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("init")
    ntp_parser = subcommands.add_parser("ntp")
    ntp_parser.add_argument("--silent", action="store_true")
    subcommands.add_parser("standin")
    subcommands.add_parser("selftest")
    args = parser.parse_args()
    if args.command != "init":
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143 if args.command == "selftest" else 0))
    if args.command == "ntp":
        ntp.serve(silent=args.silent)
        return
    if args.command == "standin":
        standin.serve()
        return
    if args.command == "selftest":
        raise SystemExit(selftest.run())
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    pki.generate(ROOT, os.environ.get("NETSIM_WIFI_SSID", "TraceNet"))
    signal.sigwait({signal.SIGTERM})


if __name__ == "__main__":
    main()
