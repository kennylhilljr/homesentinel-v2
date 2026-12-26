import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  timeout: 30_000,
  retries: process.env.CI ? 1 : 0,
  reporter: [["list"], ["html", { open: "never" }]],
  use: {
    baseURL: "http://127.0.0.1:18766", // proxy listener, as tailscale serve would connect
    extraHTTPHeaders: { "Tailscale-User-Login": "e2e-owner@example.invalid" },
    trace: "retain-on-failure",
  },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"] } },
    { name: "desktop-webkit", use: { ...devices["Desktop Safari"] } },
    { name: "phone", use: { ...devices["Pixel 7"] } },
    { name: "iphone", use: { ...devices["iPhone 13"] } }, // WebKit (dashboard FR-37.5)
  ],
  webServer: {
    command: "uv run --project .. hs serve --adapters fake --scenario e2e",
    url: "http://127.0.0.1:18765/api/v1/healthz",
    reuseExistingServer: false,
    timeout: 60_000,
    env: { HS_HOME: "../.e2e-home", HS_SETTINGS: "./e2e/settings.e2e.toml" },
  },
});
