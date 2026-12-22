// `yarn lint:no-undef` — pemeriksaan cepat yang WAJIB 0 error (CI job "Frontend (unit)"): identifier/komponen JSX
// yang tidak terdefinisi (impor lupa → crash saat runtime, build CRA hanya memberi peringatan) & aturan hooks.
// Aturan lain (peringatan bertahap) ada di eslint.config.mjs (`yarn lint`).
import react from "eslint-plugin-react";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";

export default [
  { ignores: ["build/**", "node_modules/**", "coverage/**", "plugins/**", "public/**"] },
  {
    files: ["src/**/*.{js,jsx}"],
    plugins: { react, "react-hooks": reactHooks },
    linterOptions: { reportUnusedDisableDirectives: "off" },
    languageOptions: {
      ecmaVersion: "latest",
      sourceType: "module",
      parserOptions: { ecmaFeatures: { jsx: true } },
      globals: { ...globals.browser, process: "readonly" },
    },
    settings: { react: { version: "19.0" } },
    rules: {
      "no-undef": "error",
      "react/jsx-no-undef": "error",
      "react-hooks/rules-of-hooks": "error",
    },
  },
  {
    files: ["src/**/__tests__/**/*.{js,jsx}", "src/**/*.test.{js,jsx}", "src/setupTests.js"],
    languageOptions: { globals: { ...globals.jest, ...globals.node } },
  },
  {
    files: ["src/setupProxy.js"],
    languageOptions: { sourceType: "commonjs", globals: globals.node },
  },
];
