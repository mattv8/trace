#include <Arduino.h>
#include <WiFi.h>

namespace {
constexpr size_t maxSsidLength = 32;
constexpr size_t passwordLength = 32;  // The simulator generates 16 bytes as lowercase hex.

bool provisionWifi() {
  char line[maxSsidLength + 1 + passwordLength + 1] = {};
  Serial.readBytesUntil('\n', line, sizeof(line) - 1);
  char *separator = strchr(line, ' ');
  if (!separator || separator == line || separator > line + maxSsidLength) {
    return false;
  }
  *separator = '\0';
  const char *password = separator + 1;
  if (strspn(line, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-") != strlen(line)
      || strspn(password, "0123456789abcdef") != passwordLength || strlen(password) != passwordLength) {
    return false;
  }
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  WiFi.begin(line, password);
  return true;
}
}  // namespace

void setup() {
  Serial.begin(115200);
  Serial.setTimeout(250);
  Serial.println("trace-demo:version:1.0.0");
  Serial.println("trace-demo:target:demo");
  do {
    Serial.println("hello");
  } while (!provisionWifi());
}

void loop() {
  delay(1000);
}
