"""Generate logs of three made-up services with an outage whose cause is known.

payments reloads its configuration and its database pool shrinks from 50 to 5. Requests
queue for a connection, payments times out, then orders, then the gateway. The cause is a
single INFO line, surrounded by harmless new messages.
"""

from __future__ import annotations

import gzip
import json
import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

START = datetime(2026, 3, 10, 9, 0, tzinfo=timezone.utc)
MINUTES = 120
CAUSE = "configuration reloaded"
CAUSE_TEXT = ("payments reloaded its configuration and the database pool shrank from 50 to 5 "
              "connections")


@dataclass
class Demo:
    folder: Path
    files: list[Path]
    cause_time: datetime
    outage_end: datetime
    sample_request: str  # a request that failed during the outage


def generate(folder: Path, seed: int = 7) -> Demo:
    rng = random.Random(seed)
    gateway: list[tuple[datetime, str]] = []
    orders: list[tuple[datetime, str]] = []
    payments: list[tuple[datetime, str]] = []
    cause = START + timedelta(minutes=rng.uniform(70, 85))
    trouble = cause + timedelta(seconds=rng.uniform(45, 120))
    fixed = trouble + timedelta(minutes=rng.uniform(12, 18))
    end = START + timedelta(minutes=MINUTES)

    def log_gateway(t, level, message, **fields):
        row = {"timestamp": t.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
               "level": level, "service": "gateway", "message": message, **fields}
        gateway.append((t, json.dumps(row)))

    def log_orders(t, level, message):  # this service writes local time, two hours ahead
        local = (t + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S,%f")[:-3]
        orders.append((t, f"{local} +0200 {level:<5} [worker-{rng.randint(1, 8)}] {message}"))

    def log_payments(t, level, message, **fields):
        stamp = t.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        extra = "".join(f" {k.replace('__', '.')}={v}" for k, v in fields.items())
        payments.append((t, f'ts={stamp} level={level} service=payments msg="{message}"{extra}'))

    # Normal traffic, and what happens to it during the outage.
    sample = ""
    t = START
    while t < end:
        t += timedelta(seconds=rng.expovariate(1 / 0.6))
        rid = f"req-{rng.getrandbits(48):012x}"
        order, amount = rng.randint(10_000, 99_999), rng.randint(5, 400)
        ip = f"203.0.113.{rng.randint(1, 254)}"
        ms = timedelta(milliseconds=1)
        log_orders(t + 8 * ms, "INFO", f"[{rid}] Order {order} received, {rng.randint(1, 6)} items")
        ramp = min(1.0, (t - trouble).total_seconds() / 120)
        if trouble < t < fixed and rng.random() < 0.15 + 0.6 * ramp:
            sample = sample or (rid if ramp > 0.5 else "")
            log_payments(t + 400 * ms, "warn", "waiting for a free database connection",
                         request_id=rid, queue=rng.randint(5, 80))
            log_payments(t + 3020 * ms, "error", "timeout acquiring database connection from pool",
                         request_id=rid, waited_ms=rng.randint(3000, 3050))
            payments.append((t + 3020 * ms, "java.sql.SQLTransientConnectionException: "
                             "payments-db - Connection is not available, request timed out\n"
                             "\tat com.zaxxer.hikari.pool.HikariPool.getConnection(HikariPool.java:197)\n"
                             "\tat com.shop.payments.CaptureService.capture(CaptureService.java:88)"))
            log_orders(t + 3100 * ms, "ERROR",
                       f"[{rid}] Payment failed for order {order}: upstream payments timed out")
            orders.append((t + 3100 * ms, "Traceback (most recent call last):\n"
                           '  File "/app/orders/checkout.py", line 212, in pay\n'
                           "    response = payments.capture(order)\n"
                           "requests.exceptions.ReadTimeout: read timeout=3.0"))
            log_gateway(t + 3120 * ms, "error", "upstream request failed", request_id=rid,
                        method="POST", path="/checkout", status=rng.choice((502, 504)),
                        duration_ms=rng.randint(3100, 3200), client_ip=ip)
            continue
        log_payments(t + 40 * ms, "info", "payment captured", request_id=rid, amount=amount)
        if rng.random() < 0.02:
            log_payments(t + 45 * ms, "warn", "card declined by issuer", request_id=rid)
        if rng.random() < 0.003:
            log_orders(t + 50 * ms, "ERROR", f"[{rid}] Stock lookup failed for item {order % 977}")
        status = 500 if rng.random() < 0.002 else 200
        log_gateway(t + 60 * ms, "error" if status == 500 else "info",
                    "unexpected response" if status == 500 else "request completed",
                    request_id=rid, method="POST", path="/checkout", status=status,
                    duration_ms=rng.randint(45, 180), client_ip=ip)

    # Routine messages that were always there.
    for minute in range(MINUTES):
        t = START + timedelta(minutes=minute, seconds=rng.uniform(0, 50))
        log_payments(t, "info", "health check ok", db__pool__active=rng.randint(1, 5))
        log_orders(t, "INFO", f"Catalog cache refreshed, {rng.randint(900, 990)} items")
        if minute % 10 == 3:
            log_gateway(t, "info", "user signed in", user=f"user{minute}@example.com",
                        session_token=f"demo-session-{rng.getrandbits(40):x}")
            log_orders(t, "INFO", "Reconnected to postgres://orders:demo-pass-1@10.0.4.12:5432/orders")

    # The cause, and later the fix. The fix logs the same pattern again.
    log_payments(cause, "info", CAUSE, file="/etc/payments/app.yaml", db__pool__max=5, previous=50)
    log_payments(fixed, "info", CAUSE, file="/etc/payments/app.yaml", db__pool__max=50, previous=5)

    # Harmless messages that are also new shortly before the outage.
    def before(low, high):
        return trouble - timedelta(seconds=rng.uniform(low, high))
    log_gateway(before(300, 800), "info", "TLS certificate renewed", host="shop.example.com")
    log_orders(before(150, 600), "INFO", "Feature flag checkout-banner enabled for 10% of users")
    log_orders(before(20, 400), "INFO", "Weekly sales export started")
    log_gateway(before(5, 300), "warn", "slow client, response buffered", client_ip="203.0.113.9")
    log_payments(before(5, 300), "info", "log file rotated", file="/var/log/payments/app.log")

    # A few damaged lines.
    for lines, broken in ((gateway, '{"timestamp": "2026-03-10T09:4'), (orders, "\ufffd\ufffd#!~~"),
                          (payments, "-- output truncated --")):
        for _ in range(4):
            lines.append((START + timedelta(minutes=rng.uniform(1, 60)), broken))

    folder.mkdir(parents=True, exist_ok=True)
    files = [folder / "gateway.log", folder / "orders.log", folder / "payments.log.gz"]
    for path, lines in zip(files, (gateway, orders, payments)):
        lines.sort(key=lambda item: item[0])  # stable, so stack traces stay below their entry
        data = ("\n".join(text for _, text in lines) + "\n").encode()
        path.write_bytes(gzip.compress(data, mtime=0) if path.suffix == ".gz" else data)
    return Demo(folder, files, cause, fixed, sample)


def rank_of_cause(spikes) -> int | None:
    """Position of the known cause among the suspects of the largest spike (1 is best)."""
    if not spikes:
        return None
    largest = max(spikes, key=lambda s: s.errors)
    for position, suspect in enumerate(largest.suspects, 1):
        if CAUSE in suspect.template:
            return position
    return None
