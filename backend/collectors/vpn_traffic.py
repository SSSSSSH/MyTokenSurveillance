"""
VPN traffic collector (STUB) -- source: https://jxdy.top/

Real implementation TODO: log in / authenticate against the jxdy.top
panel using VPN_TRAFFIC_COOKIE or VPN_TRAFFIC_USERNAME/PASSWORD (see
.env.example), fetch the account's remaining data allowance, and return
it. This stub returns a hardcoded placeholder value for scaffolding/
testing purposes.
"""

from __future__ import annotations

from .base import CollectorResult, ok_result

SOURCE_NAME = "vpn_traffic"


async def collect() -> CollectorResult:
    # TODO(real impl): call https://jxdy.top/ using
    # os.environ["VPN_TRAFFIC_COOKIE"] (or VPN_TRAFFIC_BASE_URL +
    # VPN_TRAFFIC_USERNAME/PASSWORD), parse the remaining data allowance
    # for the current cycle, and return ok_result(...) / error_result(...).
    return ok_result(SOURCE_NAME, value=120.5, unit="GB", raw={"stub": True})
