// craco.config.js
const path = require("path");
require("dotenv").config();

// Environment variable overrides
const config = {
  enableHealthCheck: process.env.ENABLE_HEALTH_CHECK === "true",
};

// Conditionally load health check modules only if enabled
let WebpackHealthPlugin;
let setupHealthEndpoints;
let healthPluginInstance;

if (config.enableHealthCheck) {
  WebpackHealthPlugin = require("./plugins/health-check/webpack-health-plugin");
  setupHealthEndpoints = require("./plugins/health-check/health-endpoints");
  healthPluginInstance = new WebpackHealthPlugin();
}

let webpackConfig = {
  // Tes unit (craco test = Jest bawaan react-scripts): alias "@/…" sama dengan webpack. Tes ada di
  // src/**/__tests__/*.test.js; E2E Playwright terpisah di e2e/ (yarn e2e) dan tidak ikut Jest.
  jest: {
    configure: {
      moduleNameMapper: {
        "^@/(.*)$": "<rootDir>/src/$1",
        // Jest 27 (react-scripts 5) belum membaca subpath "exports" package.json → petakan manual.
        "^@radix-ui/utils/is-development$": "<rootDir>/node_modules/@radix-ui/utils/dist/conditional/is-development.true.js",
        "^@radix-ui/utils/(.+)$": "<rootDir>/node_modules/@radix-ui/utils/dist/$1.js",
      },
    },
  },
  eslint: {
    configure: {
      extends: ["plugin:react-hooks/recommended"],
      rules: {
        "react-hooks/rules-of-hooks": "error",
        "react-hooks/exhaustive-deps": "warn",
      },
    },
  },
  webpack: {
    alias: {
      '@': path.resolve(__dirname, 'src'),
    },
    configure: (webpackConfig) => {
      // Source map mati (hemat memori) — kecuali GENERATE_SOURCEMAP=true eksplisit, untuk analisis isi bundle
      // (mis. `GENERATE_SOURCEMAP=true yarn build` lalu baca build/static/js/*.map). Default produksi tetap tanpa map.
      webpackConfig.devtool = process.env.GENERATE_SOURCEMAP === "true" ? "source-map" : false;

      // Use single-thread for babel-loader to reduce memory
      webpackConfig.module?.rules?.forEach(rule => {
        if (rule.oneOf) {
          rule.oneOf.forEach(oneOfRule => {
            if (oneOfRule.loader && oneOfRule.loader.includes('babel-loader')) {
              if (!oneOfRule.options) oneOfRule.options = {};
              oneOfRule.options.cacheDirectory = true;
            }
          });
        }
      });

      // Add ignored patterns to reduce watched directories
        webpackConfig.watchOptions = {
          ...webpackConfig.watchOptions,
          ignored: [
            '**/node_modules/**',
            '**/.git/**',
            '**/build/**',
            '**/dist/**',
            '**/coverage/**',
            '**/public/**',
        ],
      };

      // Add health check plugin to webpack if enabled
      if (config.enableHealthCheck && healthPluginInstance) {
        webpackConfig.plugins.push(healthPluginInstance);
      }
      return webpackConfig;
    },
  },
};

webpackConfig.devServer = (devServerConfig) => {
  // Add health check endpoints if enabled
  if (config.enableHealthCheck && setupHealthEndpoints && healthPluginInstance) {
    const originalSetupMiddlewares = devServerConfig.setupMiddlewares;

    devServerConfig.setupMiddlewares = (middlewares, devServer) => {
      // Call original setup if exists
      if (originalSetupMiddlewares) {
        middlewares = originalSetupMiddlewares(middlewares, devServer);
      }

      // Setup health endpoints
      setupHealthEndpoints(devServer, healthPluginInstance);

      return middlewares;
    };
  }

  return devServerConfig;
};

module.exports = webpackConfig;
