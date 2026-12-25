import random
import time
import unittest

from logdetective.finding.grouping import OVERFLOW, Grouper, mask
from logdetective.reading.reader import Entry
from logdetective.redact import redact
from logdetective.finding.timeline import MAX_BUCKETS, Timeline
from tests.helpers import TempDirTest


class Masking(TempDirTest):
    def test_variable_parts(self):
        cases = {
            "order 123 took 45.6ms": "order <N> took <N>ms",
            "user 550e8400-e29b-41d4-a716-446655440000 ok": "user <UUID> ok",
            "from 10.0.0.1:5432 up": "from <IP>:<N> up",
            "peer fe80::1ff:fe23:4567:890a up": "peer <IP> up",
            "open /var/lib/data/x.db now": "open <PATH> now",
            "open C:\\data\\x.db now": "open <PATH> now",
            "GET https://x.io/a?b=1 done": "GET <URL> done",
            "req-8f3a21bc failed": "<ID> failed",
            "commit 9fceb02d0ae598e95dc970b7 in": "commit <ID> in",
            "worker-3 on payments-db-1": "worker-<N> on payments-db-<N>",
            "mail to bob@example.com": "mail to <EMAIL>",
            "std::vector failed": "std::vector failed",
        }
        for message, expected in cases.items():
            with self.subTest(message):
                self.assertEqual(mask(message), expected)

    def test_http_status_is_kept(self):
        self.assertEqual(mask('"GET /a HTTP/1.1" 502 17'), '"GET /a HTTP/<N>" 502 <N>')
        self.assertEqual(mask("failed status=503 after 20"), "failed status=503 after <N>")


class Grouping(TempDirTest):
    def test_similar_messages_share_a_pattern(self):
        g = Grouper()
        ids = {g.add("a", "INFO", f"user {name} logged in from office {i}").id
               for i, name in enumerate(("bob", "eve", "zoe"))}
        self.assertEqual(len(ids), 1)
        self.assertEqual(g.clusters[0].template, "user <*> logged in from office <N>")

    def test_different_messages_stay_apart(self):
        g = Grouper()
        messages = ["connection pool exhausted", "connection to cache lost", "disk almost full",
                    "payment 5 accepted", "payment 5 declined by bank"]
        self.assertEqual(len({g.add("a", "INFO", m).id for m in messages}), 5)
        self.assertNotEqual(g.add("a", "INFO", "x y").id, g.add("a", "ERROR", "x y").id)
        self.assertNotEqual(g.add("a", "INFO", "x y").id, g.add("b", "INFO", "x y").id)

    def test_pattern_limit(self):
        g = Grouper(max_patterns=10)
        words = ["".join(chr(97 + (i // 26 ** k) % 26) for k in range(4)) for i in range(50)]
        for w in words:
            g.add("a", "INFO", f"{w} {w[::-1]}")
        self.assertEqual(len(g.clusters), 11)
        self.assertEqual(g.clusters[-1].template, OVERFLOW)
        self.assertEqual(g.overflowed, 40)


class Limits(unittest.TestCase):
    def test_memory_stays_bounded_with_endless_service_names(self):
        t = Timeline()
        for i in range(20_000):
            t.add(Entry(1.77e9, "INFO", f"user-{i}", "login ok", "login ok", "f", i))
        self.assertEqual(t.count, 20_000)
        self.assertLessEqual(len(t.patterns), 600)

    def test_varied_free_text_is_not_slow(self):
        rng, words = random.Random(1), ["".join(random.Random(i).choices("abcdefgh", k=6)) for i in range(5000)]
        grouper, start = Grouper(), time.process_time()
        for _ in range(8000):
            grouper.add("a", "INFO", " ".join(rng.choices(words, k=12)))
        self.assertLess(time.process_time() - start, 4)


class TimelineCounts(TempDirTest):
    def entries(self, n=5000, step=7):
        return [Entry(1.77e9 + i * step, "INFO", "a", f"job {i} done", f"raw {i}", "f", i)
                for i in range(n)]

    def test_order_does_not_matter_and_buckets_are_bounded(self):
        results = []
        for shuffle in (False, True):
            entries = self.entries()
            if shuffle:
                random.Random(3).shuffle(entries)
            t = Timeline()
            for e in entries:
                t.add(e)
            p = t.patterns[0]
            self.assertLessEqual(len(t.totals), MAX_BUCKETS)
            self.assertEqual(sum(t.totals.values()), 5000)
            results.append((t.width, t.totals, p.buckets, p.first, p.last,
                            [s.text for s in p.earliest]))
        self.assertEqual(*results)
        self.assertEqual(results[0][5], ["raw 0", "raw 1", "raw 2"])


# (text, parts that must disappear)
SECRETS = [
    ("password=hunter2 ok", ["hunter2"]),
    ('{"password": "hun ter\\"2", "a": 1}', ["hun", "ter"]),
    ('{"log": "{\\"db_password\\":\\"hunter2\\",\\"n\\":1}"}', ["hunter2"]),
    ("DB_PASSWORD: 'hunter 2'", ["hunter"]),
    ("secret_key=hunter2 password_hash: hunter3 db_pass=hunter4", ["hunter"]),
    ("the password is hunter2", ["hunter2"]),
    ("run --password hunter2 now", ["hunter2"]),
    ("api_key=abc123 X-Api-Key: def456", ["abc123", "def456"]),
    ("Authorization: Bearer abc.def.ghi", ["abc", "ghi"]),
    ('"authorization": "Basic dXNlcjpwYXNz"', ["dXNlcjpwYXNz"]),
    ("Cookie: sid=abc; theme=dark-one", ["abc", "dark-one"]),
    ("postgres://app:s3cr3t@db.local:5432/x", ["s3cr3t"]),
    ("redis://:s3cr3t@cache/0", ["s3cr3t"]),
    ("GET /x?access_token=abcdef&b=1", ["abcdef"]),
    ("got eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abc-DEF_1", ["eyJ", "DEF"]),
    ("key AKIAIOSFODNN7EXAMPLE used", ["AKIA"]),
    ("pushed with ghp_abcdefghijklmnopqrstuvwxyz0123456789", ["ghp_"]),
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIabc\nxyz", ["MIIabc", "xyz"]),
    ("mail bob.smith+x@mail.example.co.uk, bob%40example.com", ["bob", "example"]),
    # No digits in these passwords, so that masking numbers cannot hide a leak.
    ("spring.datasource.hikari.data-source-properties.main.password=correcthorse", ["horse"]),
    ('{"dsn":"postgres:\\/\\/app:correcthorse@db\\/x"}', ["horse"]),
    ("password=abc,correcthorse", ["horse"]), ("password=abc;correcthorse", ["horse"]),
    ("password=abc&correcthorse", ["horse"]), ("password=abc)correcthorse", ["horse"]),
    ('"token": ["correcthorse"]', ["horse"]), ('password={"v":"correcthorse"}', ["horse"]),
    ("password:         correcthorse", ["horse"]), ("password:\ncorrecthorse", ["horse"]),
    ("passwords=correcthorse passcode=batterystaple", ["horse", "staple"]),
    ("password_confirmation=correcthorse ssh_key=batterystaple", ["horse", "staple"]),
    ("AccountKey=correcthorse;EndpointSuffix=x", ["horse"]),
    ("https://x.blob.core/c?sv=1&sig=correcthorse", ["horse"]),
    ("<password>correcthorse</password>", ["horse"]),
    ('<ns:dbPassword type="x">correcthorse</ns:dbPassword>', ["horse"]),
    ("password%3Dcorrecthorse", ["horse"]), ("Password for bob: correcthorse", ["horse"]),
    ("postgres://app:p@correcthorse@db/x", ["horse"]),
    ("postgres://app:a/correcthorse@db/x", ["horse"]),
    ("from 192.168.10.20:80 and [2001:db8::ff00:42:8329]", ["192.168", "2001", "8329"]),
]


class Redaction(TempDirTest):
    def test_secrets_disappear(self):
        for text, hidden in SECRETS:
            for function in (redact, mask):
                with self.subTest(text, function=function.__name__):
                    result = function(text)
                    for part in hidden:
                        self.assertNotIn(part, result)

    def test_ordinary_text_is_untouched(self):
        for text in ("max_tokens=100 at 10:00:00 std::vector v1.2.3", "http://localhost:8080",
                     "token expired for user 7", "keyboard: ok, monkey=banana", "a::b",
                     "http://host:8080/a?mail=x", "token::Parser ok", "design: ok, spinning: fast",
                     "Failed password for bob from db port 2"):
            with self.subTest(text):
                self.assertEqual(redact(text), text)

    def test_samples_are_masked_before_they_are_cut(self):
        t = Timeline()
        raw = "x" * 1990 + " postgres://app:s3cr3tpassw@db/x"
        t.add(Entry(1.77e9, "INFO", "a", raw, raw, "f", 1))
        self.assertNotIn("s3c", t.patterns[0].samples[0].text)
        self.assertNotIn("s3c", t.patterns[0].template)

    def test_neighbours_of_a_secret_stay_readable(self):
        for text, expected in (
                ("password=x,user=bob, host=db", "password=<SECRET>,user=bob, host=db"),
                ("login?token=x&user=bob", "login?token=<SECRET>&user=bob"),
                ("`token=x` done", "`token=<SECRET>` done"),
                ('{"q":"password=x","b":1}', '{"q":"password=<SECRET>","b":1}')):
            self.assertEqual(redact(text), expected)

    def test_hostile_lines_do_not_hang(self):
        for unit in ("a", "a-", "1a", "a.", "/a", "password", "'\\", "a@", ":", "1.", "eyJ", "{\"", "://a:",
                     "password=a,", "<token>", "pass word for ", "password=[", "://a:b@"):
            text = unit * (16_000 // len(unit))
            start = time.process_time()
            redact(text)
            mask(text)
            self.assertLess(time.process_time() - start, 1.0, unit)
