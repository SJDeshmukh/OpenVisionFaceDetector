import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { Buffer } from 'node:buffer'
import { rmSync } from 'node:fs'
import { resolve } from 'node:path'

// https://vite.dev/config/
const basicAuthPlugin = () => ({
  name: 'basic-auth',
  configureServer(server) {
    const user = process.env.DEV_BASIC_USER
    const pass = process.env.DEV_BASIC_PASS
    if (!user || !pass) return
    const expected = 'Basic ' + Buffer.from(`${user}:${pass}`).toString('base64')
    server.middlewares.use((req, res, next) => {
      const auth = req.headers['authorization']
      if (auth === expected) return next()
      res.statusCode = 401
      res.setHeader('WWW-Authenticate', 'Basic realm="dev"')
      res.end('Authentication required')
    })
  }
})

// Legacy browser inference assets are retained outside application code only
// for migration reference. They must never be served to a browser or copied
// into a production build.
const privateEngineAssetsPlugin = () => {
  let outputDirectory = resolve(process.cwd(), 'dist')
  const isPrivatePath = value => ['/libs', '/models'].some(prefix => (
    value === prefix || value.startsWith(`${prefix}/`)
  ))

  return {
    name: 'private-engine-assets',
    configResolved(config) {
      outputDirectory = resolve(config.root, config.build.outDir)
    },
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const pathname = String(req.url || '').split('?', 1)[0]
        if (!isPrivatePath(pathname)) return next()
        res.statusCode = 404
        res.setHeader('Cache-Control', 'no-store')
        res.end('Not found')
      })
    },
    closeBundle() {
      for (const directory of ['libs', 'models']) {
        rmSync(resolve(outputDirectory, directory), { recursive: true, force: true })
      }
    },
  }
}

export default defineConfig({
  plugins: [react(), basicAuthPlugin(), privateEngineAssetsPlugin()],
  server: {
    allowedHosts: true,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:5001",
        changeOrigin: true,
        secure: false,
      },
      "/socket.io": {
        target: "http://127.0.0.1:5001",
        ws: true,
        changeOrigin: true,
        secure: false,
      },
    },
  },
})
