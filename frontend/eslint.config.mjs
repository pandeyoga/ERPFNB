// ESLint 9 (flat config) untuk `yarn lint` — dijalankan CI (job "Frontend (unit)") dengan ambang --max-warnings
// = jumlah peringatan saat ini (lihat package.json "lint"): peringatan baru menggagalkan CI, peringatan lama
// dibereskan bertahap lalu ambangnya diturunkan. Error (no-undef, jsx-no-undef, rules-of-hooks, dst.) selalu gagal.
// Build CRA (react-scripts 5) tetap memakai ESLint 8 bawaannya sendiri — berkas ini tidak memengaruhi build.
import js from "@eslint/js";
import react from "eslint-plugin-react";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";

export default [
  { ignores: ["build/**", "node_modules/**", "coverage/**", "plugins/**", "public/**"] },
  js.configs.recommended,
  {
    files: ["src/**/*.{js,jsx}"],
    plugins: { react, "react-hooks": reactHooks },
    languageOptions: {
      ecmaVersion: "latest",
      sourceType: "module",
      parserOptions: { ecmaFeatures: { jsx: true } },
      globals: { ...globals.browser, process: "readonly" },
    },
    settings: { react: { version: "19.0" } },
    rules: {
      // JSX: variabel yang dipakai di JSX dianggap terpakai; komponen tak terdefinisi = error
      "react/jsx-uses-vars": "error",
      "react/jsx-no-undef": "error",
      "react/jsx-key": "warn",
      "react/no-danger-with-children": "error",
      "react/jsx-no-duplicate-props": "error",
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "warn",
      "no-unused-vars": ["warn", { args: "none", ignoreRestSiblings: true, caughtErrors: "none" }],
      // Bawaan "recommended" yang sudah dilanggar kode lama → peringatan (masuk ambang), bukan error
      "no-empty": ["warn", { allowEmptyCatch: true }],
      "no-useless-escape": "warn",
      "no-prototype-builtins": "warn",
      "no-case-declarations": "warn",
      "no-control-regex": "warn",
      "no-misleading-character-class": "warn",
      "no-irregular-whitespace": "warn",
      "no-cond-assign": ["warn", "except-parens"],
      "no-unused-expressions": "off",
    },
  },
  {
    files: ["src/**/__tests__/**/*.{js,jsx}", "src/**/*.test.{js,jsx}", "src/setupTests.js"],
    languageOptions: { globals: { ...globals.jest, ...globals.node } },
    rules: {
      // Jest menyimpan identitas modul lintas berkas tes dalam satu worker: tiruan tanpa `virtual` dan dengan `virtual` untuk
      // komponen yang sama saling merusak, tergantung urutan jalan. Jadi semuanya virtual.
      "no-restricted-syntax": ["error", {
        selector: "CallExpression[callee.object.name='jest'][callee.property.name='mock'][arguments.0.value='react-router-dom'][arguments.length!=3]",
        message: "Tiruan react-router-dom harus { virtual: true } (argumen ketiga jest.mock).",
      }],
    },
  },
  {
    files: ["src/setupProxy.js"],
    languageOptions: { sourceType: "commonjs", globals: globals.node },
  },
];
