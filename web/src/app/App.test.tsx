import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { App } from "./App";

test("the placeholder names the product", () => {
  render(<App />);
  expect(screen.getByRole("heading", { level: 1, name: "HomeSentinel" })).toBeInTheDocument();
});
