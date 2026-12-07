#
#  GoogleFindMyTools - A set of tools to interact with the Google Find My API
#  Copyright © 2024 Leon Böttger. All rights reserved.
#
"""gRPC-over-HTTP/2 transport for ``google.internal.fmd.FmdApiService``.

This mirrors SpotApi/spot_request.py - httpx with HTTP/2, gRPC framing from
SpotApi/grpc_parser.py and the shared account-wide query throttle - but
targets the phone backend and mints an ``android_device_manager`` token
instead of a Spot token. That scope is the same one Nova already uses, and
it is the one Find Hub uses for FMD.
"""

import logging
import time

import httpx
from bs4 import BeautifulSoup

from Auth.adm_token_retrieval import get_adm_token
from Auth.username_provider import get_username
from NovaApi.query_throttle import query_throttle
from SpotApi.grpc_parser import GrpcParser

logger = logging.getLogger(__name__)

FMD_HOST = "findmydevice-pa.googleapis.com"
FMD_SERVICE = "google.internal.fmd.FmdApiService"
FMD_REQUEST_TIMEOUT_S = 30


def fmd_request(method: str, payload: bytes) -> bytes:
    """Call *method* on the FMD service and return the response message bytes.

    *method* is the bare RPC name ("ListDevices", "ExecuteAction"). The
    returned bytes are the concatenated protobuf message, with the gRPC
    frame header stripped - use FmdApi.fmd_proto to decode it.
    """
    url = f"https://{FMD_HOST}/{FMD_SERVICE}/{method}"
    token = get_adm_token(get_username())

    headers = {
        "User-Agent": "com.google.android.gms/244433022 grpc-java-cronet/1.69.0-SNAPSHOT",
        "Content-Type": "application/grpc",
        "Te": "trailers",
        "Authorization": "Bearer " + token,
    }

    grpc_payload = GrpcParser.construct_grpc(payload)

    query_throttle.wait_turn()
    start = time.monotonic()
    try:
        with httpx.Client(http2=True, timeout=FMD_REQUEST_TIMEOUT_S) as client:
            response = client.post(url, headers=headers, content=grpc_payload)
    except httpx.HTTPError as exc:
        raise RuntimeError(f"FMD request to {method} failed: {exc}") from exc
    elapsed = time.monotonic() - start

    logger.info(
        "FMD request %s: %d bytes payload, %.2fs latency, status %s",
        method, len(grpc_payload), elapsed, response.status_code,
    )

    if response.status_code != 200:
        error_text = _error_text(response.text)
        logger.warning("FMD request to %s failed with %s: %s", method, response.status_code, error_text)
        raise RuntimeError(f"FMD request to {method} failed with {response.status_code}: {error_text}")

    # A failing unary gRPC call can come back as HTTP 200 with no message
    # body, carrying the real status in the (not exposed by httpx) trailers.
    # Say that plainly instead of surfacing GrpcParser's "Invalid GRPC
    # payload" from a zero-length body.
    if not response.content:
        raise RuntimeError(
            f"FMD request to {method} returned an empty gRPC response "
            "(the service reported an error in the unread trailers)"
        )

    return GrpcParser.extract_grpc_payload(response.content)


def _error_text(html: str) -> str:
    lines = [" ".join(line.split()) for line in BeautifulSoup(html, "html.parser").get_text().splitlines()]
    return " ".join(line for line in lines if line)
