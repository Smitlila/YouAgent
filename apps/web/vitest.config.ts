import path from "node:path";
import { defineConfig } from "vitest/config";

export default defineConfig({
  resolve: { alias: { "@": path.resolve(import.meta.dirname) } },
  test: {
    environment: "node",
    include: ["**/*.test.ts", "**/*.test.tsx"],
    exclude: ["node_modules/**", ".next/**"],
    restoreMocks: true,
    coverage: {
      provider: "v8",
      // D-025: Vitest covers the logic modules; user flows are covered by Playwright.
      include: ["lib/**/*.ts"],
      exclude: ["lib/**/*.test.ts"],
      reporter: ["text-summary", "text"],
      thresholds: { lines: 70, functions: 70, branches: 70, statements: 70 },
    },
  },
});
