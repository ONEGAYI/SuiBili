import { useEffect, useRef, useState } from 'react'
import { ImageOff } from 'lucide-react'

export interface CoverReader {
  covers(ids:string[]):Promise<Record<string,string|null>>
}

// The library debounces fast scrolling. Short proposals paint their first four covers immediately.
export function useCovers(api: CoverReader, ids:string[], delay=0) {
  const cache=useRef(new Map<string,string|null>())
  const updating=useRef(false)
  const [revision,refresh]=useState(0)
  const wanted=ids.join(',')
  useEffect(()=>{
    const timer=setTimeout(async ()=>{
      if(updating.current) return
      const misses=ids.filter(id=>!cache.current.has(id)).slice(0,delay?16:4)
      if(!misses.length) return
      updating.current=true
      try {
        const result=await api.covers(misses)
        misses.forEach(id=>cache.current.set(id,result[id]??null))
      } catch {
        misses.forEach(id=>cache.current.set(id,null))
      } finally {
        updating.current=false
        refresh(v=>v+1)
      }
    },delay)
    return ()=>clearTimeout(timer)
  },[wanted,revision,delay])
  return (id:string)=>cache.current.get(id)
}

export function Cover({src,time}:{src?:string|null;time?:string}) {
  return <div className="cover">
    {src?<img alt="" src={src} draggable={false}/>:<ImageOff size={18}/>}
    {time && <span>{time}</span>}
  </div>
}
