import fs from 'node:fs'
import path from 'node:path'
import tailwind from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { build as bundle } from 'esbuild'
import { defineConfig, type Plugin } from 'vite'
import brand from '../../docs/assets/brand.json'

/** favicon.svg: the brand's penguin (docs/assets/brand.json, its idle frame), drawn at build time so it cannot drift
 * from the brand */
function favicon(): Plugin {
  return {
    name: 'frostline-favicon',
    apply: 'build',
    generateBundle() {
      const rows = brand.penguin.frames.idle as string[]
      const colors = brand.penguin.colors as Record<string, string>
      const px = rows.flatMap((row, y) =>
        [...row].flatMap((k, x) => (k === '.' ? [] : [`<rect x="${x}" y="${y}" width="1.02" height="1.02" fill="${colors[k]}"/>`])),
      )
      const box = `-0.5 -0.5 ${rows[0].length + 1} ${rows.length + 1}`
      this.emitFile({
        type: 'asset',
        fileName: 'favicon.svg',
        source: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${box}" shape-rendering="crispEdges">${px.join('')}</svg>\n`,
      })
    },
  }
}

/** dist/licenses.txt: the name, version, licence and licence files of every package the build bundles. The minified
 * bundle keeps no comments, and MIT, Apache-2.0 and OFL-1.1 code must travel with its notices. */
function licenses(): Plugin {
  return {
    name: 'frostline-licenses',
    apply: 'build',
    generateBundle() {
      const dirs = new Set<string>()
      for (const id of this.getModuleIds()) {
        // a plugin's virtual id starts with \0 (commonjs proxies) and may carry a ?query
        const m = id.replace(/^\0/, '').replace(/\\/g, '/').match(/^(\/.*\/node_modules\/(?:@[^/]+\/)?[^/?]+)\//)
        if (m && fs.existsSync(path.join(m[1], 'package.json'))) dirs.add(m[1])
      }
      const parts = [...dirs]
        .map((dir) => {
          const pkg = JSON.parse(fs.readFileSync(path.join(dir, 'package.json'), 'utf8'))
          const files = fs.readdirSync(dir).filter((f) => /^(licen[cs]e|copying|notice)(\.|-|$)/i.test(f)).sort()
          const texts = files.map((f) => fs.readFileSync(path.join(dir, f), 'utf8').trim())
          return { name: `${pkg.name} ${pkg.version}`, text: [`${pkg.name} ${pkg.version} (${pkg.license})`, ...texts].join('\n\n') }
        })
        .sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0))
      const rule = '\n\n' + '-'.repeat(72) + '\n\n'
      this.emitFile({
        type: 'asset',
        fileName: 'licenses.txt',
        source: `Third-party code in this build (${parts.length} packages)${rule}${parts.map((p) => p.text).join(rule)}\n`,
      })
    },
  }
}

/** the opening (src/boot.ts), bundled into the page's HTML: it has to run with the first bytes, not a round trip later. The
 * server allows this one script by its hash (live.py). The page's styles come after it: what it draws does not wait for them,
 * and the page's own code still does. */
function opening(): Plugin {
  return {
    name: 'frostline-opening',
    transformIndexHtml: {
      order: 'post',
      async handler(html) {
        const out = await bundle({ entryPoints: ['src/boot.ts'], bundle: true, minify: true, write: false, format: 'iife', target: 'es2022', legalComments: 'none' })
        const code = out.outputFiles[0].text.trim().replaceAll('</script', '<\\/script')
        const styles: string[] = []
        return html
          .replace(/\n *(<link rel="stylesheet"[^>]*>)/g, (_, link: string) => (styles.push(link), ''))
          .replace('<!--boot-->', () => `<script>${code}</script>${styles.map((link) => '\n    ' + link).join('')}`)
      },
    },
  }
}

// One build for both servers: live.py serves it at / (Devices) and serve.py at /r/<id>/ (Change). Its files live under
// /canvas/, so a bundle's own files under /r/<id>/ never collide with the page's.
export default defineConfig({
  base: '/canvas/',
  plugins: [react(), tailwind(), favicon(), licenses(), opening()],
  // the scene renderer's worker (review/live/scene/worker.js) is a classic one, for CanvasKit's loader, and imports its modules
  worker: { format: 'iife', rollupOptions: { output: { inlineDynamicImports: true } } },
  build: {
    outDir: 'dist',
    assetsDir: 'assets',
    sourcemap: false,
    chunkSizeWarningLimit: 900,
    // the libraries apart from the page: over a slow link the files come side by side, and a new version of the page leaves the
    // libraries in the browser's cache
    rollupOptions: {
      output: {
        manualChunks: (id) => (/node_modules\/(react|react-dom|scheduler)\//.test(id) ? 'react' : /node_modules\/(motion|framer-motion|motion-dom|motion-utils)\//.test(id) ? 'motion' : undefined),
      },
    },
  },
})
