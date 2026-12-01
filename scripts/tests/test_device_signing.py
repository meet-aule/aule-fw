"""Aule's device sign-in, checked against the server's published examples.

main/device_signing.cc is compiled unchanged with the real cJSON. The fixtures are
meet-aule/aule-sw contracts/device/examples (copied at 0099429), signed there with the
test key 00 01 .. 1f. On the board the HMAC comes from the eFuse key through the HMAC
peripheral; here Python's hmac stands in for that peripheral only. Everything the
firmware itself does (the signed message, the hex, the request bodies, reading the
answer) is the firmware's code.
"""

import hashlib
import hmac
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "device-contract"
TEST_KEY = bytes(range(32))

DRIVER = textwrap.dedent(r'''
    #include "device_signing.h"

    #include <cstdio>
    #include <cstdlib>
    #include <iostream>
    #include <iterator>
    #include <string>

    using namespace device_signing;

    static const char* Name(SessionOutcome outcome) {
        switch (outcome) {
            case SessionOutcome::kOpened: return "opened";
            case SessionOutcome::kRefused: return "refused";
            case SessionOutcome::kNotLinked: return "not_linked";
            case SessionOutcome::kNoSessionLeft: return "no_session_left";
            case SessionOutcome::kBusy: return "busy";
            case SessionOutcome::kFailed: return "failed";
            case SessionOutcome::kClockNotSet: return "clock_not_set";
            case SessionOutcome::kNotSigned: return "not_signed";
        }
        return "?";
    }

    int main(int argc, char** argv) {
        const std::string command = argc > 1 ? argv[1] : "";
        const std::string input((std::istreambuf_iterator<char>(std::cin)),
                                std::istreambuf_iterator<char>());
        if (command == "hex") {
            std::cout << HexLower(reinterpret_cast<const uint8_t*>(input.data()), input.size());
        } else if (command == "session-message" && argc == 4) {
            std::cout << SessionMessage(argv[2], std::strtoll(argv[3], nullptr, 10));
        } else if (command == "session-body" && argc == 5) {
            std::cout << SessionRequestBody(argv[2], std::strtoll(argv[3], nullptr, 10), argv[4]);
        } else if (command == "activation-body" && argc == 5) {
            std::cout << ActivationRequestBody(argv[2], argv[3], argv[4]);
        } else if (command == "route" && argc == 4) {
            std::cout << RouteUrl(argv[2], argv[3]);
        } else if (command == "next" && argc == 4) {
            std::cout << NextTimestamp(std::strtoll(argv[2], nullptr, 10),
                                       std::strtoll(argv[3], nullptr, 10));
        } else if (command == "is-token") {
            std::cout << (IsRoomToken(input) ? "yes" : "no");
        } else if (command == "parse" && argc == 4) {
            auto answer = ParseSessionAnswer(std::atoi(argv[2]), input, argv[3]);
            std::cout << Name(answer.outcome) << '\n'
                      << answer.token << '\n'
                      << answer.expires_in_seconds << '\n'
                      << answer.retry_after_seconds;
        } else {
            return 2;
        }
        return 0;
    }
''')


def compact(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


class DeviceSigningTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = shlex.split(os.environ.get("CXX", "c++"))
        if not compiler or shutil.which(compiler[0]) is None:
            raise unittest.SkipTest("requires a host C++23 compiler")
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        build = Path(cls.directory.name)
        flags = shlex.split(os.environ.get("MCP_CJSON_CFLAGS", "-I/usr/include/cjson"))
        libs = shlex.split(os.environ.get("MCP_CJSON_LIBS", "-lcjson"))
        probe = subprocess.run(
            compiler + ["-std=c++23", *flags, "-x", "c++", "-", *libs, "-o", str(build / "probe")],
            input="#include <cJSON.h>\nint main() { cJSON_Delete(cJSON_CreateObject()); }\n",
            text=True, capture_output=True,
        )
        if probe.returncode:
            raise unittest.SkipTest("requires C++23 and cJSON: " + probe.stderr)
        driver = build / "driver.cc"
        driver.write_text(DRIVER)
        cls.binary = build / "device_signing"
        compiled = subprocess.run(
            compiler + ["-std=c++23", "-fno-exceptions", "-Wall", "-Wextra", "-Werror", *flags,
                        f"-I{ROOT / 'main'}", str(driver), str(ROOT / "main/device_signing.cc"),
                        *libs, "-o", str(cls.binary)],
            text=True, capture_output=True,
        )
        if compiled.returncode:
            raise RuntimeError("device_signing host compile failed:\n" + compiled.stderr)

    def run_driver(self, *args, stdin=b""):
        result = subprocess.run([str(self.binary), *map(str, args)], input=stdin,
                                capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.decode()

    def sign(self, message):
        """The HMAC peripheral's part, then the firmware's hex."""
        digest = hmac.new(TEST_KEY, message.encode(), hashlib.sha256).digest()
        return self.run_driver("hex", stdin=digest)

    @staticmethod
    def example(name):
        raw = (FIXTURES / name).read_text()
        return json.loads(raw)

    def test_session_request_reproduces_the_contract_example_byte_for_byte(self):
        example = self.example("session.request.json")
        message = self.run_driver("session-message", example["serial_number"],
                                  example["timestamp"])
        self.assertEqual(message, f"session:AULE-0001:{example['timestamp']}")
        signature = self.sign(message)
        self.assertEqual(signature, example["hmac"])
        body = self.run_driver("session-body", example["serial_number"], example["timestamp"],
                               signature)
        self.assertEqual(body, compact(example))
        # The schema allows no other field.
        self.assertEqual(set(json.loads(body)), {"serial_number", "timestamp", "hmac"})

    def test_activation_request_reproduces_the_contract_example_byte_for_byte(self):
        example = self.example("activate.request.json")
        signature = self.sign(example["challenge"])
        self.assertEqual(signature, example["hmac"])
        body = self.run_driver("activation-body", example["serial_number"],
                               example["challenge"], signature)
        self.assertEqual(body, compact(example))

    def test_a_wrong_key_does_not_reproduce_the_signature(self):
        example = self.example("session.request.json")
        message = self.run_driver("session-message", example["serial_number"],
                                  example["timestamp"])
        digest = hmac.new(bytes(32), message.encode(), hashlib.sha256).digest()
        self.assertNotEqual(self.run_driver("hex", stdin=digest), example["hmac"])

    def test_hex_is_lowercase_and_complete(self):
        self.assertEqual(self.run_driver("hex", stdin=bytes([0, 0x0f, 0xa0, 0xff])),
                         "000fa0ff")

    def test_routes_sit_next_to_the_check_in_url(self):
        self.assertEqual(self.run_driver("route", "https://device.meetaule.com/ota/", "session"),
                         "https://device.meetaule.com/ota/session")
        self.assertEqual(self.run_driver("route", "https://device.meetaule.com/ota", "activate"),
                         "https://device.meetaule.com/ota/activate")

    def test_each_signed_timestamp_is_greater_than_the_last(self):
        self.assertEqual(self.run_driver("next", 1796112000, 0), "1796112000")
        self.assertEqual(self.run_driver("next", 1796112000, 1796112000), "1796112001")
        self.assertEqual(self.run_driver("next", 1796111990, 1796112005), "1796112006")

    def parse(self, status, body="", retry_after=""):
        outcome, token, expires, retry = self.run_driver(
            "parse", status, retry_after, stdin=body.encode()).split("\n")
        return outcome, token, int(expires), int(retry)

    def test_the_contract_session_answer_opens_a_session(self):
        body = (FIXTURES / "session.response.json").read_text()
        example = json.loads(body)
        self.assertEqual(self.parse(201, body),
                         ("opened", example["token"], example["expiresInSeconds"], 0))

    def test_each_error_status_of_the_contract_has_its_outcome(self):
        error = '{"error":{"code":"x","message":"y"}}'
        self.assertEqual(self.parse(403, error)[0], "refused")
        self.assertEqual(self.parse(409, error)[0], "not_linked")
        self.assertEqual(self.parse(402, error)[0], "no_session_left")
        self.assertEqual(self.parse(503, error, "30"), ("busy", "", 0, 30))
        self.assertEqual(self.parse(429, error, " 7 "), ("busy", "", 0, 7))
        self.assertEqual(self.parse(503, error, "Wed, 21 Oct 2026 07:28:00 GMT"),
                         ("busy", "", 0, 0))
        self.assertEqual(self.parse(500, error)[0], "failed")
        self.assertEqual(self.parse(404, "")[0], "failed")

    def test_a_malformed_session_answer_is_not_used(self):
        valid = json.loads((FIXTURES / "session.response.json").read_text())
        for change in [
            {"token": "not-a-jwt"},
            {"token": "a.b.c d"},
            {"token": "a..c"},
            {"token": "a.b.c." + "x"},
            {"token": "x" * 4097 + ".b.c"},
            {"token": 5},
            {"expiresInSeconds": 0},
            {"expiresInSeconds": 12.5},
            {"expiresInSeconds": "1200"},
            {"expiresInSeconds": 10 ** 9},
        ]:
            with self.subTest(change=change):
                self.assertEqual(self.parse(201, compact({**valid, **change}))[0], "failed")
        missing = dict(valid)
        del missing["token"]
        self.assertEqual(self.parse(201, compact(missing))[0], "failed")
        self.assertEqual(self.parse(201, "[]")[0], "failed")
        self.assertEqual(self.parse(201, "{")[0], "failed")

    def test_room_tokens_have_the_shape_the_bridge_accepts(self):
        self.assertEqual(self.run_driver("is-token", stdin=b"aA0-_.bB1.cC2"), "yes")
        for bad in [b"", b"a.b", b"a.b.c.d", b".b.c", b"a.b.", b"a.b+.c", b"a.b.c\n"]:
            with self.subTest(token=bad):
                self.assertEqual(self.run_driver("is-token", stdin=bad), "no")


if __name__ == "__main__":
    unittest.main()
