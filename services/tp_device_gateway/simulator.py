"""ZKTeco SenseFace 7B (iClock Proxy/1.09) ADMS simulator for DEV/REVIEW & QA testing."""
from __future__ import annotations

import argparse
import urllib.error
import urllib.parse
import urllib.request


class SenseFaceSimulator:
    """Emulates exact ZKTeco iClock Proxy/1.09 HTTP requests observed from SenseFace 7B."""

    def __init__(self, base_url: str, *, serial: str = "8116244400150", timeout: float = 10.0, token: str = ""):
        self.base_url = base_url.rstrip("/")
        self.serial = serial
        self.timeout = timeout
        self.token = token

    def _request(self, method: str, path: str, body: bytes | None = None) -> tuple[int, str]:
        headers = {
            "User-Agent": "iClock Proxy/1.09",
            "Accept": "*/*",
            "Connection": "close",
        }
        if body is not None:
            headers["Content-Type"] = "text/plain; charset=utf-8"
        if self.token:
            headers["X-Device-Token"] = self.token
        req = urllib.request.Request(f"{self.base_url}{path}", data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return int(resp.status), resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            return int(exc.code), exc.read().decode("utf-8", errors="replace")

    def handshake(self) -> tuple[int, str]:
        qs = urllib.parse.urlencode({"SN": self.serial, "options": "all", "pushver": "2.4.1", "language": "69"})
        return self._request("GET", f"/iclock/cdata?{qs}")

    def heartbeat(self) -> tuple[int, str]:
        qs = urllib.parse.urlencode({"SN": self.serial})
        return self._request("GET", f"/iclock/getrequest?{qs}")

    def push_attlog(self, rows: list[str], *, stamp: str = "1766000001") -> tuple[int, str]:
        qs = urllib.parse.urlencode({"SN": self.serial, "table": "ATTLOG", "Stamp": stamp})
        body = ("\n".join(rows) + "\n").encode("utf-8")
        return self._request("POST", f"/iclock/cdata?{qs}", body=body)

    def push_raw_table(self, table: str, body_text: str, *, stamp: str = "1766000002") -> tuple[int, str]:
        qs = urllib.parse.urlencode({"SN": self.serial, "table": table, "Stamp": stamp})
        return self._request("POST", f"/iclock/cdata?{qs}", body=body_text.encode("utf-8"))

    def devicecmd(self, body_text: str = "ID=1&Return=0&CMD=INFO") -> tuple[int, str]:
        qs = urllib.parse.urlencode({"SN": self.serial})
        return self._request("POST", f"/iclock/devicecmd?{qs}", body=body_text.encode("utf-8"))

    def push_querydata(self, table: str, body_text: str) -> tuple[int, str]:
        qs = urllib.parse.urlencode({"SN": self.serial, "table": table})
        return self._request("POST", f"/iclock/querydata?{qs}", body=body_text.encode("utf-8"))

    def fetch_photo(self, photo_path_with_qs: str) -> tuple[int, bytes]:
        headers = {"User-Agent": "iClock Proxy/1.09", "Connection": "close"}
        req = urllib.request.Request(f"{self.base_url}{photo_path_with_qs}", headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return int(resp.status), resp.read()
        except urllib.error.HTTPError as exc:
            return int(exc.code), exc.read()


def format_attlog_row(
    pin: str,
    local_ts: str,
    *,
    status: str = "0",
    verify: str = "15",
    work_code: str = "0",
    reserved1: str = "0",
    reserved2: str = "0",
    tx_id: str = "",
) -> str:
    cols = [pin, local_ts, status, verify, work_code, reserved1, reserved2]
    if tx_id:
        cols.append(f"TX={tx_id}")
    return "\t".join(cols)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ZKTeco SenseFace 7B ADMS Simulator")
    parser.add_argument("--url", default="http://127.0.0.1:18091", help="Gateway base URL")
    parser.add_argument("--serial", default="8116244400150", help="Device serial number")
    parser.add_argument("--pin", required=True, help="Employee PIN on device")
    parser.add_argument("--time", required=True, help="Local timestamp YYYY-MM-DD HH:MM:SS")
    parser.add_argument("--status", default="0", help="Punch status (0=In/default, 1=Out)")
    parser.add_argument("--verify", default="15", help="Verify mode (15=Face)")
    parser.add_argument("--tx-id", default="", help="Optional transaction ID")
    parser.add_argument("--handshake", action="store_true", help="Send handshake before push")
    args = parser.parse_args(argv)

    sim = SenseFaceSimulator(args.url, serial=args.serial)
    if args.handshake:
        st, body = sim.handshake()
        print(f"HANDSHAKE {st}: {body.splitlines()[0] if body else ''}")
    row = format_attlog_row(args.pin, args.time, status=args.status, verify=args.verify, tx_id=args.tx_id)
    st, body = sim.push_attlog([row])
    print(f"ATTLOG {st}: {body.strip()}")
    return 0 if st == 200 else 1


if __name__ == "__main__":
    raise SystemExit(main())
