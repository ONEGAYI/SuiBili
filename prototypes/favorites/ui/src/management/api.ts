// Persistent browser binding is origin-scoped. No Bilibili session exists in the browser.
function openDevice(): Promise<string> {
  return new Promise((resolve, reject) => {
    const fail = () => reject(new Error('STORE_UNAVAILABLE'))
    const connection = indexedDB.open('suibili-console', 1)
    connection.onupgradeneeded = () => connection.result.createObjectStore('binding')
    connection.onerror = fail
    connection.onblocked = fail
    connection.onsuccess = () => {
      const db = connection.result
      // A single read/write transaction prevents two new tabs claiming different IDs.
      const tx = db.transaction('binding', 'readwrite')
      const store = tx.objectStore('binding')
      const request = store.get('browser')
      let value: string
      request.onsuccess = () => {
        value = request.result
        if (typeof value !== 'string' || !/^[a-f0-9]{64}$/.test(value)) {
          value = Array.from(crypto.getRandomValues(new Uint8Array(32)), n => n.toString(16).padStart(2,'0')).join('')
          store.put(value, 'browser')
        }
      }
      tx.oncomplete = () => { db.close(); resolve(value) }
      tx.onabort = () => { db.close(); fail() }
    }
  })
}

export function createClient(device: () => Promise<string>, send: typeof fetch) {
  let session = ''
  let issued = 0
  let received = 0
  return async function request<T>(action: string, data: object = {}): Promise<T> {
    const previous = session
    const order = ++issued
    const headers = new Headers({
      'Content-Type':'application/json',
      'X-SuiBili-Device':await device(),
    })
    if (previous) headers.set('X-SuiBili-Session', previous)
    const response = await send('/api/' + action, {
      method:'POST', mode:'same-origin', redirect:'error', credentials:'omit', cache:'no-store',
      headers, body:JSON.stringify(data),
    }).catch(() => { throw new Error('NETWORK_ERROR') })
    const reply = await response.json().catch(() => null)
    if (!reply || typeof reply !== 'object') throw new Error('BAD_RESPONSE')
    if (action !== 'auth.status' && previous !== session) throw new Error('SESSION_EXPIRED')
    if (!response.ok || reply.error) {
      const code = typeof reply.error === 'string' && /^[A-Za-z][A-Za-z0-9_]{1,63}$/.test(reply.error)
        ? reply.error : 'BAD_RESPONSE'
      if (!action.startsWith('auth.') && ['SESSION_EXPIRED','LOGIN_REQUIRED','ACCESS_DENIED'].includes(code)) {
        window.dispatchEvent(new Event('suibili-session-expired'))
      }
      throw new Error(code)
    }
    if (action === 'auth.status') {
      if (order < received) throw new Error('SESSION_EXPIRED')
      received = order
      session = reply.trusted && typeof reply.session_id === 'string' ? reply.session_id : ''
    }
    return reply as T
  }
}

let binding: Promise<string> | undefined
export const api = createClient(() => binding ??= openDevice(), (...args) => fetch(...args))
