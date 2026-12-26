import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

// Vitest has no global hooks here, so Testing Library cannot register this by itself.
afterEach(cleanup);
