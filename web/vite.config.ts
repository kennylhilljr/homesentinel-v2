import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  build: {
    // The Content-Security-Policy of spec 13.6 refuses data: URIs for fonts, so inline nothing.
    assetsInlineLimit: 0,
  },
});
