# ReportWright, bundled

`reportwright.js` is [@reportwright/engine](https://www.npmjs.com/package/@reportwright/engine) 1.0.1 (MIT) with its
dependencies, bundled for the browser so ApiMan keeps no build step and no install. `fonts/` is
[@reportwright/fonts](https://www.npmjs.com/package/@reportwright/fonts) 1.0.1 `public/fonts` (fonts under the SIL OFL,
see the OFL-*.txt files; HarfBuzz under MIT). ApiMan loads them only when a report is made (js/run-reports.js).

Rebuilt with:

```bash
npm install --ignore-scripts @reportwright/engine@1.0.1 @reportwright/fonts@1.0.1 esbuild
echo "export { render, defaultFontStore, validate, createSubsetter, exportPdf, exportXlsx, exportDocx, exportPptx, exportHtml, exportCsv } from '@reportwright/engine';" > entry.mjs
npx esbuild entry.mjs --bundle --format=esm --platform=browser --target=es2022 --minify --legal-comments=external --outfile=reportwright.js
cp node_modules/@reportwright/fonts/public/fonts/* node_modules/@reportwright/fonts/public/harfbuzz-subset.wasm fonts/
```
