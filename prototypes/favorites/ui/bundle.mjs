// Ship the self-contained page and bundled license notices. No Node dependency at runtime.
import { readFileSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'

for (const file of ['index.html','THIRD_PARTY.md']) {
  const source = readFileSync(resolve('dist', file),'utf8')
    .replaceAll('\r\n','\n').replace(/^[ \t]+$/gm,'').trimEnd()+'\n'
  if (file === 'index.html' && (!source.includes('<script type="module"') ||
    source.includes('/src/main.tsx') || /<script[^>]* src=/.test(source))) {
    throw new Error('Desktop entry is not self-contained')
  }
  writeFileSync(resolve('../../../src/suibili/desktop', file),source)
}
