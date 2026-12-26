
"""Make logs to test logdetective with.

    python3 -m tests.generate_logs --suite test-logs     many small logs of one known outage
    python3 -m tests.generate_logs --size-mb 500         one big random log, to measure speed

To test another format, add a line to FORMATS. tests/test_generated_logs.py then checks it.
"""

import argparse
import gzip
import json
import os
import random
from datetime import datetime, timedelta

SERVERS = ["jboss-node-01", "jboss-node-02", "wildfly-prod-01"]
THREADS = [
    "default task-1", "default task-12",
    "http-nio-8080-exec-3", "pool-5-thread-2",
    "scheduler-1", "ForkJoinPool.commonPool-worker-3"
]

LEVELS = ["INFO", "INFO", "INFO", "DEBUG", "WARN", "ERROR"]

COMPONENTS = [
    "org.jboss.as.server",
    "org.jboss.as.controller",
    "org.hibernate.SQL",
    "org.springframework.web",
    "org.springframework.security",
    "com.example.application.UserService",
    "com.example.application.OrderService",
    "com.example.application.PaymentService",
    "com.example.application.AuthController",
    "org.apache.catalina.core",
    "com.zaxxer.hikari.pool.HikariPool",
    "org.apache.activemq",
    "org.jboss.threads"
]

MESSAGES = {
    "INFO": [
        "Application started successfully",
        "HTTP request processed successfully",
        "User authentication successful",
        "Database connection established",
        "Transaction committed successfully",
        "EJB deployment completed",
        "REST endpoint invoked",
        "Cache refreshed successfully",
        "Scheduled job completed",
        "Connection returned to pool"
    ],
    "DEBUG": [
        "Entering method execute()",
        "SQL query executed in 12ms",
        "Loading application configuration",
        "Request headers parsed",
        "Session validated",
        "Hibernate entity loaded",
        "Processing business transaction"
    ],
    "WARN": [
        "Connection pool is nearing maximum capacity",
        "Slow SQL query detected: execution time 3500ms",
        "Authentication failed for user admin",
        "Deprecated API usage detected",
        "HTTP request exceeded expected response time",
        "Retrying connection to remote service",
        "Session timeout approaching",
        "Cache miss detected"
    ],
    "ERROR": [
        "java.lang.NullPointerException: Cannot invoke method on null object",
        "org.springframework.dao.DataAccessException: Database access failed",
        "java.sql.SQLTransientConnectionException: Connection is not available",
        "java.net.SocketTimeoutException: Read timed out",
        "javax.ejb.EJBException: Transaction failed",
        "org.hibernate.exception.ConstraintViolationException: Constraint violation",
        "java.lang.IllegalStateException: Unexpected application state",
        "org.springframework.security.AccessDeniedException: Access denied",
        "java.lang.OutOfMemoryError: Java heap space",
        "org.jboss.as.server.deployment.DeploymentUnitProcessingException: Deployment failed"
    ]
}

STACKS = [
"""java.lang.NullPointerException: Cannot invoke "String.length()" because "value" is null
    at com.example.application.UserService.processUser(UserService.java:142)
    at com.example.application.UserController.getUser(UserController.java:87)
    at java.base/jdk.internal.reflect.NativeMethodAccessorImpl.invoke0(Native Method)
    at java.base/java.lang.reflect.Method.invoke(Method.java:568)
    at org.springframework.web.method.support.InvocableHandlerMethod.invokeForRequest(InvocableHandlerMethod.java:218)
    at org.springframework.web.servlet.DispatcherServlet.doDispatch(DispatcherServlet.java:1089)
    at org.springframework.web.servlet.FrameworkServlet.processRequest(FrameworkServlet.java:1014)
    at jakarta.servlet.http.HttpServlet.service(HttpServlet.java:614)
    at org.apache.catalina.core.ApplicationFilterChain.doFilter(ApplicationFilterChain.java:166)""",

"""org.springframework.dao.DataAccessException: Could not execute statement
    at org.springframework.orm.jpa.vendor.HibernateJpaDialect.convertHibernateAccessException(HibernateJpaDialect.java:341)
    at org.springframework.orm.jpa.AbstractEntityManagerFactoryBean.translateExceptionIfPossible(AbstractEntityManagerFactoryBean.java:550)
    at org.springframework.dao.support.ChainedPersistenceExceptionTranslator.translateExceptionIfPossible(ChainedPersistenceExceptionTranslator.java:61)
    at org.springframework.dao.support.DataAccessUtils.translateIfNecessary(DataAccessUtils.java:242)
    at com.example.application.OrderRepository.save(OrderRepository.java:56)
Caused by: java.sql.SQLIntegrityConstraintViolationException: Duplicate entry
    at com.mysql.cj.jdbc.exceptions.SQLError.createSQLException(SQLError.java:117)
    at com.mysql.cj.jdbc.ClientPreparedStatement.executeInternal(ClientPreparedStatement.java:916)""",

"""java.net.SocketTimeoutException: Read timed out
    at java.base/sun.nio.ch.NioSocketImpl.timedRead(NioSocketImpl.java:288)
    at java.base/sun.nio.ch.NioSocketImpl.implRead(NioSocketImpl.java:314)
    at java.base/java.net.Socket$SocketInputStream.read(Socket.java:966)
    at org.apache.http.impl.io.SessionInputBufferImpl.streamRead(SessionInputBufferImpl.java:137)
    at com.example.application.ExternalApiClient.call(ExternalApiClient.java:112)
    at com.example.application.PaymentService.processPayment(PaymentService.java:203)"""
]

ANGULAR_MESSAGES = [
    "Angular application initialized",
    "Router navigation completed",
    "HTTP GET /api/users returned 200",
    "HTTP POST /api/orders returned 201",
    "ExpressionChangedAfterItHasBeenCheckedError",
    "NG0100: Expression changed after it was checked",
    "HttpErrorResponse: 401 Unauthorized",
    "HttpErrorResponse: 500 Internal Server Error",
    "Cannot read properties of undefined (reading 'id')",
    "ChunkLoadError: Loading chunk failed",
    "Zone.js: Error in Promise rejection",
    "Component destroyed",
    "Change detection cycle completed",
    "JWT token refreshed successfully",
    "Lazy-loaded module loaded successfully"
]

HTTP_PATHS = [
    "/api/users",
    "/api/users/123",
    "/api/orders",
    "/api/orders/456",
    "/api/auth/login",
    "/api/payments",
    "/api/products",
    "/api/health",
    "/api/reports",
    "/api/admin/config"
]

IPS = [
    "192.168.1.15", "192.168.1.20",
    "10.0.0.15", "10.0.0.21",
    "172.16.0.10", "127.0.0.1"
]

def timestamp(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S,%f")[:-3]

def generate_line(dt):
    level = random.choice(LEVELS)
    server = random.choice(SERVERS)
    thread = random.choice(THREADS)
    component = random.choice(COMPONENTS)
    message = random.choice(MESSAGES[level])

    return (
        f"{timestamp(dt)} {level:<5} "
        f"[{thread}] [{server}] "
        f"{component} - {message}"
    )

def generate_stack(dt):
    stack = random.choice(STACKS)
    return f"{timestamp(dt)} ERROR [default task-8] {stack}"

def generate_json(dt):
    event = {
        "@timestamp": dt.isoformat(),
        "level": random.choice(LEVELS),
        "service": "customer-api",
        "environment": "production",
        "host": random.choice(SERVERS),
        "thread": random.choice(THREADS),
        "logger": random.choice(COMPONENTS),
        "traceId": f"{random.randint(100000,999999):06x}",
        "message": random.choice(MESSAGES["INFO"]),
        "duration_ms": random.randint(1, 5000),
        "userId": random.randint(1000, 9999)
    }
    return json.dumps(event)

def generate_access(dt):
    ip = random.choice(IPS)
    method = random.choice(["GET", "POST", "PUT", "DELETE"])
    path = random.choice(HTTP_PATHS)
    status = random.choices(
        [200, 201, 400, 401, 403, 404, 500, 503],
        weights=[50, 10, 5, 5, 3, 5, 15, 7]
    )[0]
    duration = random.randint(2, 6000)

    return (
        f'{ip} - - [{dt.strftime("%d/%b/%Y:%H:%M:%S +0000")}] '
        f'"{method} {path} HTTP/1.1" {status} '
        f'{random.randint(100, 50000)} "-" "Mozilla/5.0" '
        f'{duration}ms'
    )

def generate_angular(dt):
    level = random.choice(["INFO", "WARN", "ERROR"])
    return (
        f"{timestamp(dt)} {level} [angular-client] "
        f"{random.choice(ANGULAR_MESSAGES)}"
    )

def generate_event(dt):
    choice = random.random()

    if choice < 0.65:
        return generate_line(dt)

    if choice < 0.75:
        return generate_json(dt)

    if choice < 0.85:
        return generate_access(dt)

    if choice < 0.95:
        return generate_angular(dt)

    return generate_stack(dt)

# ---------------------------------------------------------------- the test suite
#
# Every "structured" file tells the same story in another log format: an hour of normal traffic, a
# harmless new message, a configuration change (the cause), and seconds later a wave of errors.
# "bad" files hold that story with damage. "unstructured" files hold text that is hardly a log.

START = datetime(2026, 12, 20, 9, 0, 0)  # UTC
CAUSE_AT = START + timedelta(minutes=40)
CAUSE = "Configuration reloaded: datasource max-pool-size=5 (was 50)"
CAUSE_WORDS = "Configuration reloaded"
SHORT = {"DEBUG": "D", "INFO": "I", "WARN": "W", "ERROR": "E"}
SYSLOG = {"DEBUG": 7, "INFO": 6, "WARN": 4, "ERROR": 3}


class Event:
    def __init__(self, at, level, logger, message, trace=()):
        self.at, self.level, self.logger, self.message = at, level, logger, message
        self.trace = list(trace)
        self.service = logger.rsplit(".", 1)[-1]
        self.request = f"req-{random.getrandbits(40):010x}"
        self.thread = random.choice(THREADS)
        self.server = random.choice(SERVERS)
        self.pid = 4000 + sum(map(ord, self.service)) % 900
        self.ip = random.choice(IPS)
        self.ms = random.randint(2, 900)
        self.method, self.path, self.status = "GET", random.choice(HTTP_PATHS[:-1]), 200


def story(per_minute=60, chaotic=False):
    """The events of the outage, in order. Each message belongs to one component, as in real
    programs, unless it should be chaotic."""
    events = []
    source = {m: COMPONENTS[i % len(COMPONENTS)] for i, m in enumerate(sum(MESSAGES.values(), []))}
    for minute in range(60):
        for _ in range(per_minute):
            at = START + timedelta(minutes=minute, seconds=random.uniform(0, 59.9))
            level = random.choices(["INFO", "DEBUG", "WARN", "ERROR"], [80, 12, 7, 1])[0]
            message = random.choice(MESSAGES[level])
            event = Event(at, level, random.choice(COMPONENTS) if chaotic else source[message], message)
            event.status = {"WARN": 404, "ERROR": 500}.get(level, 200)
            events.append(event)
    events.append(Event(CAUSE_AT - timedelta(minutes=4), "INFO", COMPONENTS[6], "Weekly sales export started"))
    cause = Event(CAUSE_AT, "INFO", COMPONENTS[7], CAUSE)
    cause.method, cause.path = "PUT", HTTP_PATHS[-1]
    events.append(cause)
    for i in range(600):
        at = CAUSE_AT + timedelta(seconds=20 + i * 0.5 + random.random())
        trace = STACKS[1].split("\n")[1:] if i % 10 == 0 else ()
        event = Event(at, "ERROR", COMPONENTS[7],
                      f"Payment {random.randint(10000, 99999)} failed: Connection is not available, "
                      f"request timed out after {random.randint(30000, 30100)}ms", trace)
        event.path, event.status = "/api/payments", 503
        events.append(event)
    return sorted(events, key=lambda e: e.at)


def iso(at, digits=3, end="Z"):
    return at.strftime("%Y-%m-%dT%H:%M:%S") + (f".{at.microsecond:06d}"[:digits + 1] if digits else "") + end


def with_trace(line, event):
    return "\n".join([line, *event.trace])


def as_json(event, **fields):
    if event.trace:
        fields["stack_trace"] = "\n".join(event.trace)
    return json.dumps(fields)


def jboss(e):
    return with_trace(f"{timestamp(e.at)} {e.level:<5} [{e.logger}] ({e.thread}) {e.message}", e)


def access(e):
    return (f'{e.ip} - - [{e.at.strftime("%d/%b/%Y:%H:%M:%S +0000")}] "{e.method} {e.path} HTTP/1.1" {e.status} '
            f'{e.ms * 7} "-" "Mozilla/5.0" {e.ms}ms')


def java_util_logging(e):
    level = {"ERROR": "SEVERE", "WARN": "WARNING", "DEBUG": "FINE"}.get(e.level, e.level)
    hour = e.at.strftime("%I").lstrip("0")
    return with_trace(f"{e.at.strftime('%b %d, %Y')} {hour}{e.at.strftime(':%M:%S %p')} {e.logger} invoke\n"
                      f"{level}: {e.message}", e)


def container(e, wrap):
    """What Docker and Kubernetes do: wrap every single line, also those of a stack trace."""
    return "\n".join(wrap(line) for line in [f"{e.level} [{e.logger}] {e.message}", *e.trace])


def journal(e):
    return json.dumps({"__REALTIME_TIMESTAMP": str(int((e.at - datetime(1970, 1, 1)).total_seconds() * 1e6)),
                       "PRIORITY": str(SYSLOG[e.level]), "_SYSTEMD_UNIT": f"{e.service}.service".lower(),
                       "SYSLOG_IDENTIFIER": e.service.lower(), "_PID": str(e.pid),
                       "MESSAGE": "\n".join([e.message, *e.trace])})


def event_xml(e):
    level = {"ERROR": 2, "WARN": 3, "INFO": 4, "DEBUG": 5}[e.level]
    return (f"<Event><System><Provider Name='{e.service}'/><Level>{level}</Level>"
            f"<TimeCreated SystemTime='{iso(e.at, 6)}'/></System><EventData><Data>{e.message}</Data></EventData></Event>")


def event_viewer(e):
    """An event as Windows writes it, with its message in several lines."""
    message = "&#13;&#10;".join([e.message, "", *(line.replace("<", "&lt;") for line in e.trace)])
    return event_xml(e).replace("<Level>", "<EventID Qualifiers='0'>1000</EventID><Level>", 1).replace(
        "</Event>", f"<RenderingInfo Culture='en-US'><Message>{message}</Message></RenderingInfo></Event>")


FORMATS = {
    "jboss.log": jboss,
    "log4j-kafka-style.log": lambda e: with_trace(f"[{timestamp(e.at)}] {e.level} [{e.thread}]: {e.message} ({e.logger})", e),
    "logback-spring.log": lambda e: with_trace(
        f"{iso(e.at)} {e.level:>5} {e.pid} --- [{e.thread[-15:]:>15}] {e.logger[-40:]:<40} : {e.message}", e),
    "java-util-logging.log": java_util_logging,
    "python.log": lambda e: with_trace(
        f"{timestamp(e.at)} - {e.service} - {e.level.replace('WARN', 'WARNING')} - {e.message}", e),
    "logfmt.log": lambda e: f'time="{iso(e.at, 0)}" level={e.level.lower()} msg="{e.message}" component={e.service} dur={e.ms}ms',
    "json-ecs.json": lambda e: as_json(e, **{"@timestamp": iso(e.at), "log.level": e.level, "service.name": e.service,
                                             "message": e.message, "trace.id": e.request}),
    "json-nested.json": lambda e: as_json(e, timestamp=iso(e.at), log={"level": e.level, "logger": e.logger},
                                          service={"name": e.service}, message=e.message),
    "json-pino.json": lambda e: as_json(e, level={"DEBUG": 20, "INFO": 30, "WARN": 40, "ERROR": 50}[e.level],
                                        time=int((e.at - datetime(1970, 1, 1)).total_seconds() * 1000), pid=e.pid,
                                        hostname=e.server, name=e.service, msg=e.message),
    "json-zap.json": lambda e: as_json(e, level=e.level.lower(), ts=(e.at - datetime(1970, 1, 1)).total_seconds(),
                                       logger=e.service, caller="pay/main.go:88", msg=e.message),
    "json-gcp.json": lambda e: as_json(e, severity=e.level.replace("WARN", "WARNING"), timestamp=iso(e.at, 6),
                                       textPayload=e.message, resource={"labels": {"container_name": e.service}}),
    "json-serilog-clef.json": lambda e: as_json(e, **{"@t": iso(e.at, 6), "@m": e.message, "SourceContext": e.logger,
                                                       **({"@l": {"ERROR": "Error", "WARN": "Warning", "DEBUG": "Debug"}[e.level]}
                                                          if e.level != "INFO" else {})}),
    "docker.json": lambda e: container(e, lambda line: json.dumps(
        {"log": line + "\n", "stream": "stderr" if e.level == "ERROR" else "stdout", "time": iso(e.at, 6)})),
    "kubernetes-cri.log": lambda e: container(e, lambda line:
                                              f"{iso(e.at, 6)} {'stderr' if e.level == 'ERROR' else 'stdout'} F {line}"),
    "docker-compose.log": lambda e: container(e, lambda line: f"{e.service.lower() + '-1':<24} | {iso(e.at)} {line}"),
    "klog.log": lambda e: f"{SHORT[e.level].replace('D', 'I')}{e.at.strftime('%m%d %H:%M:%S.%f')} {e.pid:>7} controller.go:{e.ms}] {e.message}",
    "syslog-rfc3164.log": lambda e: f"<{128 + SYSLOG[e.level]}>{e.at.strftime('%b')} {e.at.day:>2} {e.at.strftime('%H:%M:%S')} {e.server} {e.service}[{e.pid}]: {e.message}",
    "syslog-rfc5424.log": lambda e: f"<{128 + SYSLOG[e.level]}>1 {iso(e.at)} {e.server} {e.service} {e.pid} - - {e.message}",
    "syslog-plain.log": lambda e: f"{e.at.strftime('%b')} {e.at.day:>2} {e.at.strftime('%H:%M:%S')} {e.server} {e.service}[{e.pid}]: {e.level}: {e.message}",
    "journal.json": journal,
    "nginx-access.log": access,
    "nginx-error.log": lambda e: f"{e.at.strftime('%Y/%m/%d %H:%M:%S')} [{e.level.lower()}] {e.pid}#0: *{e.ms} {e.message}, client: {e.ip}",
    "apache-error.log": lambda e: f"[{e.at.strftime('%a %b %d %H:%M:%S.%f %Y')}] [proxy:{e.level.lower()}] [pid {e.pid}] [client {e.ip}:5{e.ms:04d}] {e.message}",
    "iis-w3c.log": lambda e: f"{e.at.strftime('%Y-%m-%d %H:%M:%S')} 10.0.0.5 {e.method} {e.path} - 443 - {e.ip} Mozilla/5.0 {e.status} 0 0 {e.ms}",
    "postgres.log": lambda e: f"{timestamp(e.at).replace(',', '.')} UTC [{e.pid}] app@shop {e.level.replace('INFO', 'LOG').replace('WARN', 'WARNING').replace('DEBUG', 'LOG')}:  {e.message}",
    "mysql-error.log": lambda e: f"{iso(e.at, 6)} {e.ms} [{ {'WARN': 'Warning', 'ERROR': 'ERROR'}.get(e.level, 'Note')}] [MY-01{e.ms:04d}] [Server] {e.message}",
    "redis.log": lambda e: f"{e.pid}:M {e.at.strftime('%d %b %Y %H:%M:%S')}.{e.at.microsecond // 1000:03d} {dict(DEBUG='.', INFO='*', WARN='#', ERROR='#')[e.level]} {'Error: ' if e.level == 'ERROR' else ''}{e.message}",
    "rails.log": lambda e: f"{SHORT[e.level]}, [{iso(e.at, 6, '')} #{e.pid}] {e.level:>5} -- : {e.message}",
    "dotnet.log": lambda e: f"{e.at.strftime('%m/%d/%Y %I:%M:%S %p')} [{e.level.title()}] {e.logger}: {e.message}",
    "csv.csv": lambda e: f'{iso(e.at)},{e.level},{e.service},"{e.message}",{e.ms}',
    "tab-separated.tsv": lambda e: f"{iso(e.at)}\t{e.level}\t{e.service}\t{e.message}\t{e.ms}",
    "epoch-seconds.log": lambda e: f"{(e.at - datetime(1970, 1, 1)).total_seconds():.3f} {e.level} {e.service}: {e.message}",
    "epoch-milliseconds.log": lambda e: f"{int((e.at - datetime(1970, 1, 1)).total_seconds() * 1000)} {e.level} {e.service}: {e.message}",
    "european-dates.log": lambda e: f"{e.at.strftime('%d.%m.%Y %H:%M:%S')} {e.level} {e.service}: {e.message}",
    "windows-event.xml": event_xml,
    "aws-lambda.log": lambda e: f"{iso(e.at)}\t{e.request}\t{e.level}\t{e.message}",
    "colored.log": lambda e: f"\x1b[90m{iso(e.at)}\x1b[0m \x1b[3{dict(ERROR=1, WARN=3).get(e.level, 2)}m{e.level}\x1b[0m \x1b[1m{e.service}\x1b[0m {e.message}",
    "unknown-level-names.log": lambda e: f"{iso(e.at)} {dict(ERROR='FAILURE', WARN='ATTENTION').get(e.level, 'OK')} {e.service}: {e.message}",
}
HEADERS = {"iis-w3c.log": "#Software: Microsoft Internet Information Services 10.0\n#Fields: date time s-ip cs-method "
                          "cs-uri-stem cs-uri-query s-port cs-username c-ip cs(User-Agent) sc-status sc-substatus "
                          "sc-win32-status time-taken\n",
           "csv.csv": "timestamp,level,service,message,duration_ms\n"}


def damage_some(lines, share, how):
    """Damage a share of the lines, but never the cause: nobody can find a line that is gone."""
    return [how(line) if random.random() < share and CAUSE_WORDS not in line else line for line in lines]


def broken_variants():
    """Yield (name, content, what to expect). All start from good JBoss or JSON lines."""
    events = story()
    lines = "\n".join(jboss(e) for e in events).split("\n")
    text = "\n".join(lines) + "\n"
    records = [FORMATS["json-ecs.json"](e) for e in events]
    cut = lambda line: line[:random.randint(1, max(2, len(line) - 1))]
    noise = lambda line: "".join(chr(random.randint(33, 1000)) for _ in range(random.randint(5, 200)))
    good = {"spike": True, "cause": CAUSE_WORDS}
    yield "truncated-lines.log", "\n".join(damage_some(lines, 0.1, cut)).encode(), good
    yield "truncated-json.json", "\n".join(damage_some(records, 0.1, cut)).encode(), good
    yield "random-noise.log", "\n".join(damage_some(lines, 0.1, noise)).encode("utf-8", "replace"), good
    yield "json-and-text-mixed.log", "\n".join(random.choice([a, b]) for a, b in zip(
        [jboss(e) for e in events], records)).encode(), good
    yield "five-formats-in-one-file.log", "\n".join(FORMATS[random.choice(
        ["jboss.log", "json-ecs.json", "logfmt.log", "syslog-rfc5424.log", "python.log"])](e) for e in events).encode(), good
    yield "shuffled.log", "\n".join(random.sample([jboss(e) for e in events], len(events))).encode(), good
    yield "every-line-twice.log", "\n".join(line for e in events for line in [jboss(e)] * 2).encode(), good
    yield "any-message-from-anywhere.log", "\n".join(jboss(e) for e in story(chaotic=True)).encode(), good
    yield "windows-line-ends.log", text.replace("\n", "\r\n").encode(), good
    yield "old-mac-line-ends.log", text.replace("\n", "\r").encode(), good
    yield "utf16.log", text.encode("utf-16"), good
    yield "utf8-with-bom.log", b"\xef\xbb\xbf" + text.encode(), good
    yield "latin1.log", text.replace("Payment", "Zahlung \u00fcber\u00e4llig").encode("latin-1"), good
    yield "nul-bytes.log", text.encode().replace(b" failed", b"\0 failed", 40), good
    yield "blank-lines-everywhere.log", text.replace("\n", "\n\n   \n").encode(), good
    yield "impossible-dates.log", "\n".join(damage_some(lines, 0.1, lambda x: x.replace("2026-12-20", "2026-13-45", 1))).encode(), good
    yield "clock-jumps.log", "\n".join(damage_some(lines, 0.002, lambda x: x.replace("2026-12-20", random.choice(
        ["1970-01-01", "2099-12-31", "2016-02-29"]), 1))).encode(), good
    yield "half-written-last-line.log", text.encode()[:-40], good
    yield "one-huge-line.log", (text[:len(text) // 2].rsplit("\n", 1)[0] + "\n" + timestamp(CAUSE_AT) + " INFO "
                                + "x" * 5_000_000 + "\n" + text[len(text) // 2:].split("\n", 1)[1]).encode(), good
    yield "html-and-scripts.log", text.replace("Payment", "<script>alert(1)</script><img src=x onerror=alert(2)> Payment").encode(), good
    yield "terminal-tricks.log", text.replace("Payment", "\x1b]0;owned\x07\x1b[2J\u202e Payment").encode(), good
    yield "secrets.log", text.replace("Payment", "password=hunter2secret token=" + "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789 "
                                                 "mail=jane.doe@example.com Payment").encode(), good
    packed = gzip.compress(text.encode())
    yield "good.log.gz", packed, good
    yield "cut-off.log.gz", packed[:len(packed) * 9 // 10], good
    yield "not-really-gzip.log.gz", text.encode(), good
    yield "gzip-without-the-name.log", packed, good
    yield "corrupt.log.gz", packed[:len(packed) // 2] + bytes(200) + packed[len(packed) // 2 + 200:], {}
    yield "empty.log", b"", {"entries": 0}
    yield "only-newlines.log", b"\n" * 5000, {"entries": 0}
    yield "binary.log", random.randbytes(200_000), {"entries": 0}


def unstructured_variants():
    """Yield (name, content, what to expect) for text that is hardly a log."""
    good = {"spike": True, "cause": CAUSE_WORDS}
    events = story()
    prose = ["Checked the server room, all quiet.", "Called the vendor about the payment thing.",
             "TODO: ask Sam why it is slow", "It crashed again!!! error error error", "Lunch."]
    yield "notes-without-times.txt", "\n".join(random.choice(prose) for _ in range(2000)).encode(), {"entries": 0}
    yield "free-text-with-times.log", "\n".join(
        f"{timestamp(e.at)} " + (f"oh no, {e.message}" if e.level == "ERROR" else e.message) for e in events).encode(), good
    yield "time-of-day-only.log", "\n".join(f"{e.at.strftime('%H:%M:%S')} {e.level} {e.message}" for e in events).encode(), good
    yield "serilog-console.log", "\n".join(
        f"[{e.at.strftime('%H:%M:%S')} {dict(DEBUG='DBG', INFO='INF', WARN='WRN', ERROR='ERR')[e.level]}] {e.message}"
        for e in events).encode(), good
    yield "time-at-the-end.log", "\n".join(f"{e.level} {e.service} {e.message} at {iso(e.at)}" for e in events).encode(), {"entries": 0}
    yield "kernel-uptime.log", "\n".join(f"[{(e.at - START).total_seconds() + 90:12.6f}] {e.service}: {e.message}"
                                         for e in events).encode(), {"entries": 0}
    yield "only-stack-traces.log", "\n\n".join(random.choice(STACKS) for _ in range(500)).encode(), {"entries": 0}
    yield "pretty-printed-json.json", "\n".join(json.dumps(json.loads(FORMATS["json-ecs.json"](e)), indent=2)
                                                for e in events).encode(), good
    yield "json-array.json", json.dumps([json.loads(FORMATS["json-ecs.json"](e)) for e in events]).encode(), good
    yield "json-array-by-line.json", ("[\n" + ",\n".join(FORMATS["json-ecs.json"](e) for e in events) + "\n]\n").encode(), good
    yield "multi-line-sql.log", "\n".join(
        f"{timestamp(e.at)} {e.level} {e.message}\n  SELECT *\n  FROM orders o\n  WHERE o.id = {e.ms}\n;" for e in events).encode(), good
    yield "event-viewer-one-line.xml", ("<?xml version=\"1.0\" encoding=\"utf-8\" standalone=\"yes\"?>\n<Events>"
                                        + "".join(map(event_viewer, events)) + "</Events>").encode(), good


def structured_variants(seed):
    """The same story in every format."""
    for name, line in FORMATS.items():
        random.seed(f"{seed} {name}")  # so a new format does not change the other files
        events = story()
        text = HEADERS.get(name, "") + "\n".join(line(e) for e in events) + "\n"
        web = name in ("nginx-access.log", "iis-w3c.log")  # these cannot say why, only what was called
        yield name, text.encode(), {"spike": True, "events": len(events), "errors": 600,
                                    "cause": "admin/config" if web else CAUSE_WORDS}


GROUPS = ("structured", "bad", "unstructured")


def write_suite(folder, seed=1, groups=GROUPS):
    """Write the files and expected.json, which says what a good tool should find."""
    expected = {}
    # Some formats leave out the year or the day; then the date of the file has to help.
    written = (START + timedelta(hours=1) - datetime(1970, 1, 1)).total_seconds()
    for group in groups:
        os.makedirs(os.path.join(folder, group), exist_ok=True)
        random.seed(f"{seed} {group}")
        variants = {"structured": lambda: structured_variants(seed), "bad": broken_variants,
                    "unstructured": unstructured_variants}[group]()
        for name, data, truth in variants:
            path = os.path.join(folder, group, name)
            with open(path, "wb") as f:
                f.write(data)
            os.utime(path, (written, written))
            expected[f"{group}/{name}"] = truth
    result = {"spike_at": (CAUSE_AT + timedelta(seconds=20)).isoformat(), "files": expected}
    with open(os.path.join(folder, "expected.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
    return result


def main():
    parser = argparse.ArgumentParser(prog="python3 -m tests.generate_logs",
                                     description="Make logs to test logdetective with.")
    parser.add_argument("--size-mb", type=int, default=100, help="size of the one big log (default: 100)")
    parser.add_argument("--output", default="application.log", help="where to write it (default: application.log)")
    parser.add_argument("--suite", metavar="FOLDER",
                        help="instead write many small files: good, bad and unstructured logs of a known outage")
    parser.add_argument("--seed", type=int, help="same seed, same logs")
    args = parser.parse_args()
    if args.suite:
        made = write_suite(args.suite, 1 if args.seed is None else args.seed)
        print(f"Wrote {len(made['files'])} files to {args.suite}. The cause to find: {CAUSE}")
        return
    random.seed(args.seed)

    target_size = args.size_mb * 1024 * 1024
    current_size = 0

    dt = datetime.now() - timedelta(days=7)
    lines = 0

    print(f"Generating {args.size_mb} MB of synthetic logs...")

    with open(args.output, "w", encoding="utf-8") as f:
        while current_size < target_size:
            dt += timedelta(milliseconds=random.randint(10, 5000))

            line = generate_event(dt)

            # Occasionally append multiline stack traces
            if random.random() < 0.025:
                line += "\n" + random.choice(STACKS)

            line += "\n"
            f.write(line)

            current_size += len(line.encode("utf-8"))
            lines += 1

            if lines % 100000 == 0:
                print(
                    f"{current_size / 1024 / 1024:.1f} MB generated"
                )

    print("\nGeneration completed!")
    print(f"File: {args.output}")
    print(f"Size: {current_size / 1024 / 1024:.2f} MB")
    print(f"Events: {lines:,}")

if __name__ == "__main__":
    main()
