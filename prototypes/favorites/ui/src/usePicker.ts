import { useEffect, useRef, useState, type PointerEvent } from 'react'
import { change, intersect, paint, range, type RowBounds } from './selection'

interface Gesture {
  kind: 'paint' | 'box'
  base: Set<string>
  start: string
  pointer: number
  x: number
  y: number
  currentX: number
  currentY: number
  rows: RowBounds[]
  extend: boolean
  raf: number
}

export function usePicker(ids: string[], picked: Set<string>, update: (ids: Set<string>) => void,
  stride?:number, holdRows?: (base: Set<string> | undefined) => void) {
  const list = useRef<HTMLDivElement>(null)
  const drag = useRef<Gesture | null>(null)
  const anchor = useRef('')
  const [rect, setRect] = useState<React.CSSProperties>()
  const scope = ids.join(',')

  useEffect(()=>{
    function shortcut(event:KeyboardEvent) {
      if(!ids.length || document.querySelector('[role=menu],dialog[open]') ||
          event.target instanceof HTMLInputElement) return
      if (drag.current) {
        if(event.key==='Escape') end(true)
        return
      }
      if ((event.ctrlKey||event.metaKey) && event.code==='KeyA') {
        event.preventDefault()
        update(change(picked,ids,'all'))
      }
      if (event.key==='Escape') update(change(picked,ids,'clear'))
    }
    window.addEventListener('keydown',shortcut)
    return ()=>window.removeEventListener('keydown',shortcut)
  })

  function end(cancel = false) {
    const g = drag.current
    if (!g) return
    cancelAnimationFrame(g.raf)
    drag.current = null
    holdRows?.(undefined)
    setRect(undefined)
    if (list.current?.hasPointerCapture(g.pointer)) list.current.releasePointerCapture(g.pointer)
    if (cancel) update(g.base)
  }

  useEffect(() => {
    function leave() { end(true) }
    window.addEventListener('blur', leave)
    return () => {
      window.removeEventListener('blur', leave)
      end()
    }
  }, [scope])

  function draw(g: Gesture) {
    const area = list.current!
    const bounds = area.getBoundingClientRect()
    const y = Math.min(area.scrollHeight, Math.max(0, g.currentY - bounds.top + area.scrollTop))
    if (g.kind === 'paint') {
      const to = g.rows.find(row => y < row.bottom) ?? g.rows.at(-1)!
      update(paint(g.base, ids, g.start, to.id))
    } else {
      const x = Math.min(area.clientWidth - 1, Math.max(0, g.currentX - bounds.left))
      if (Math.abs(x - g.x) + Math.abs(y - g.y) < 4) {
        setRect(undefined)
        update(g.base)
        return
      }
      setRect({left:Math.min(x,g.x), top:Math.min(y,g.y),
        height:Math.abs(y-g.y), width:Math.abs(x-g.x)})
      const crossed = intersect(g.rows, g.y, y)
      const base = g.extend ? g.base : change(g.base, ids, 'clear')
      update(change(base, crossed, g.extend ? 'invert' : 'all'))
    }
  }

  function scroll(g: Gesture) {
    if (g !== drag.current || !list.current) return
    const area = list.current
    const bounds = area.getBoundingClientRect()
    const edge = Math.min(0, g.currentY - bounds.top - 26) + Math.max(0, g.currentY - bounds.bottom + 26)
    if (edge !== 0) {
      const old = area.scrollTop
      area.scrollTop += Math.sign(edge) * Math.min(20, Math.ceil(Math.abs(edge)/2))
      if (old !== area.scrollTop) draw(g)
    }
    g.raf = requestAnimationFrame(() => scroll(g))
  }

  function toggle(id: string, shift: boolean) {
    if (shift && anchor.current) {
      update(change(picked, range(ids, anchor.current, id), 'all'))
    } else {
      anchor.current = id
      update(change(picked, [id], 'invert'))
    }
  }

  function down(e: PointerEvent<HTMLDivElement>) {
    if (e.button !== 0 || drag.current || !ids.length) return
    const hit = e.target as Element
    const area = e.currentTarget
    const bounds = area.getBoundingClientRect()
    if (hit.closest('button:not([role=checkbox]),input,[data-radix-collection-item]') ||
        e.clientX - bounds.left >= area.clientWidth) return
    const row = hit.closest<HTMLElement>('[data-video]')
    const start = row?.dataset.video ?? ''
    const box = !row || !!hit.closest('.marquee-origin')
    e.preventDefault()
    if (!box) {
      row!.querySelector<HTMLElement>('[role=checkbox]')!.focus({preventScroll:true})
      if (e.shiftKey) { toggle(start, true); return }
      anchor.current = start
    } else area.focus({preventScroll:true})

    const rows = stride ? ids.map((id,i)=>({id,top:i*stride,bottom:(i+1)*stride})) :
      Array.from(area.querySelectorAll<HTMLElement>('[data-video]'), el => {
      const r = el.getBoundingClientRect()
      const top = r.top - bounds.top + area.scrollTop
      return {id: el.dataset.video!, top, bottom: top + r.height}
    })
    const g: Gesture = {
      kind: box ? 'box' : 'paint', start, base:picked, rows, pointer:e.pointerId,
      x:e.clientX - bounds.left, y:e.clientY - bounds.top + area.scrollTop,
      currentX:e.clientX, currentY:e.clientY, extend:e.ctrlKey || e.metaKey, raf:0
    }
    area.setPointerCapture(e.pointerId)
    drag.current = g
    holdRows?.(picked)
    if (!box) draw(g)
    g.raf = requestAnimationFrame(() => scroll(g))
  }

  function move(e: PointerEvent<HTMLDivElement>) {
    const g = drag.current
    if (!g || e.pointerId !== g.pointer) return
    g.currentX = e.clientX
    g.currentY = e.clientY
    draw(g)
  }

  return { list, rect, toggle, dragging:drag, end,
    events: { onPointerDown:down, onPointerMove:move,
      onPointerUp:(e: PointerEvent<HTMLDivElement>) => {
        if (drag.current?.pointer === e.pointerId) { move(e); end() }
      },
      onLostPointerCapture:() => end(true), onPointerCancel:() => end(true)
    }
  }
}
