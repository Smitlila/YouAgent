import nextCoreWebVitals from "eslint-config-next/core-web-vitals";
import nextTypescript from "eslint-config-next/typescript";
import jsxA11y from "eslint-plugin-jsx-a11y";

/**
 * Next.js rules (React, hooks, import) plus typescript-eslint, and the full jsx-a11y
 * recommended set (Next enables only a few of its rules). The plugin itself is registered by
 * eslint-config-next, so only its rules are added here.
 */
const config = [
  ...nextCoreWebVitals,
  ...nextTypescript,
  {
    rules: {
      ...jsxA11y.flatConfigs.recommended.rules,
      "@typescript-eslint/no-explicit-any": "error",
      "@typescript-eslint/consistent-type-imports": "error",
      "@typescript-eslint/no-unused-vars": ["error", { argsIgnorePattern: "^_" }],
      "no-console": ["error", { allow: ["warn", "error"] }],
      "react/jsx-no-target-blank": "error",
    },
  },
  { ignores: [".next/**", "coverage/**", "next-env.d.ts"] },
];

export default config;
