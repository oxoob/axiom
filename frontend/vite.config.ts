import { defineConfig } from 'vite'
import { svelte } from '@sveltejs/vite-plugin-svelte'

// During development the Vite dev server proxies API calls to the FastAPI server
// (`make dev-api`). In production FastAPI serves the built files from frontend/dist.
const api = process.env.AXIOM_API ?? 'http://127.0.0.1:8904'

export default defineConfig({
  plugins: [svelte()],
  server: {
    port: 5173,
    proxy: {
      '/api': api,
      '/health': api,
    },
  },
})
