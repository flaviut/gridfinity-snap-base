import svelte from '@astrojs/svelte'
import { defineConfig } from 'astro/config'

export default defineConfig({
  integrations: [svelte()],
  build: { format: 'file', assetsPrefix: '.' },
  vite: {
    experimental: { renderBuiltUrl: () => ({ relative: true }) },
    worker: { format: 'es' },
  },
})
