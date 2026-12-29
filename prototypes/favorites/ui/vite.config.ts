import { defineConfig } from 'vite'
import tailwindcss from '@tailwindcss/vite'
import { viteSingleFile } from 'vite-plugin-singlefile'

export default defineConfig({
  plugins: [tailwindcss(), viteSingleFile()],
  build: { target: 'es2022', modulePreload: false, license: {fileName:'THIRD_PARTY.md'} }
})
