#ifndef DEVICE_SIGNING_H
#define DEVICE_SIGNING_H

// The parts of Aule's device sign-in that do not touch hardware: the messages the device
// signs, the request bodies and the reading of the session answer. The key never leaves
// the chip (eFuse HMAC_KEY0); ota.cc computes the HMAC and calls these. Host tests
// (scripts/tests/test_device_signing.py) compile this file unchanged and check it against
// the server's published examples (meet-aule/aule-sw contracts/device).

#include <cstddef>
#include <cstdint>
#include <string>
#include <string_view>

namespace device_signing {

// HMAC-SHA256 output length.
inline constexpr size_t kSignatureBytes = 32;

// Lowercase hex, as the platform's examples and the firmware's activation send it.
std::string HexLower(const uint8_t* data, size_t length);

// What a session request signs: "session:<serial>:<unix seconds in decimal>".
std::string SessionMessage(std::string_view serial, int64_t unix_seconds);

// POST <ota>/activate body (device.activate.request.v1).
std::string ActivationRequestBody(std::string_view serial, std::string_view challenge,
                                  std::string_view hmac_hex);

// POST <ota>/session body (device.session.request.v1). The schema allows no other fields.
std::string SessionRequestBody(std::string_view serial, int64_t unix_seconds,
                               std::string_view hmac_hex);

// The URL of a route next to the check-in URL: ".../ota/" + "session".
std::string RouteUrl(std::string_view check_in_url, std::string_view route);

// Unix seconds below this mean the clock was never set from a check-in.
inline constexpr int64_t kEarliestPlausibleUnixSeconds = 1'735'689'600;  // 2025-01-01

// The next timestamp to sign: the clock, but always greater than the last one used,
// because the platform accepts each timestamp once and only increasing ones.
int64_t NextTimestamp(int64_t clock_seconds, int64_t last_signed);

enum class SessionOutcome {
    kOpened,         // 201: token and length of the session
    kRefused,        // 403: unknown device, bad signature, clock off, timestamp reused, consents
    kNotLinked,      // 409: not linked to a child yet, or the child has a session open
    kNoSessionLeft,  // 402: the family's plan has no session left
    kBusy,           // 503 or 429: try again later (Retry-After when given)
    kFailed,         // anything else, including a malformed 201 or no answer at all
    // Decided on the device, before any request:
    kClockNotSet,  // no check-in has set the clock, so no timestamp can be signed
    kNotSigned,    // no serial in eFuse, or the HMAC peripheral failed
};

struct SessionAnswer {
    SessionOutcome outcome = SessionOutcome::kFailed;
    std::string token;            // only for kOpened; kept in RAM, never logged
    int expires_in_seconds = 0;   // only for kOpened
    int retry_after_seconds = 0;  // kBusy with a Retry-After header, else 0
};

// Reads the platform's answer to POST /ota/session (device.session.response.v1).
SessionAnswer ParseSessionAnswer(int status, const std::string& body,
                                 std::string_view retry_after_header);

// A LiveKit room token: three base64url parts, as the bridge accepts it.
bool IsRoomToken(std::string_view token);

}  // namespace device_signing

#endif  // DEVICE_SIGNING_H
