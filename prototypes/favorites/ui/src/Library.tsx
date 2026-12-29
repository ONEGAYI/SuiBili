import { useEffect, useRef, useState } from 'react'
import { ArrowUp, ChevronRight, CircleOff, GalleryVerticalEnd, ImageOff, Search, ShieldCheck, X } from 'lucide-react'
import { Brand, Folder } from './Art'
import { SelectionBar, Tick } from './Shared'
import { usePicker } from './usePicker'
import './library.css'

type Video = {id:string; title:string; uploader:string; time:string; folder:number; available:boolean; invalid?:boolean; bvid?:string}
type Feed = {folders:{title:string; count:number|null}[]; rows:Video[]; done:boolean; error:string}
interface Reader {
  favorites(offset:number):Promise<Feed>
  covers(ids:string[]):Promise<Record<string,string|null>>
}
const height=96

// Only request the current viewport and a short buffer; fast scrollbar drags skip intermediate pages.
function useCovers(api: Reader, ids:string[]) {
  const cache = useRef(new Map<string,string|null>())
  const [images,show] = useState<Record<string,string|null>>({})
  const wanted = ids.join(',')
  const updating=useRef(false)
  const [revision,setRevision]=useState(0)
  useEffect(()=>{
    const timer=setTimeout(async ()=>{
      if(updating.current) return
      const misses=ids.filter(id=>!cache.current.has(id)).slice(0,16)
      if(!misses.length) return
      updating.current=true
      try {
        const result=await api.covers(misses)
        misses.forEach(id=>cache.current.set(id,result[id]??null))
      } catch {
        misses.forEach(id=>cache.current.set(id,null))
      } finally {
        updating.current=false
        show(Object.fromEntries(ids.map(id=>[id,cache.current.get(id)??null])))
        setRevision(v=>v+1)
      }
    },85)
    return ()=>clearTimeout(timer)
  },[wanted,revision])
  return (id:string)=>cache.current.get(id)??images[id]
}

export function Library() {
  const api=window.pywebview.api as unknown as Reader
  const [data,setData]=useState<Feed>({folders:[],rows:[],done:false,error:''})
  const [query,search]=useState('')
  const [folder,open]=useState(-1)
  const [picked,select]=useState(new Set<string>())
  const [details,show]=useState<Video>()
  const [view,scroll]=useState({top:0,h:650})
  const input=useRef<HTMLInputElement>(null)
  const panel=useRef<HTMLDialogElement>(null)
  const counts=Array<number>(data.folders.length).fill(0)
  const invalid=data.rows.filter(r=>r.invalid).length
  const term=query.trim().toLowerCase()
  const rows=data.rows.filter(item=>{
    counts[item.folder]++
    return (folder===-2 ? item.invalid : folder===-1 || item.folder===folder) &&
      (!term || (item.title+' '+item.uploader).toLowerCase().includes(term))
  })
  const ids=rows.map(i=>i.id)
  const picker=usePicker(ids,picked,select,height)
  const first=Math.max(0,Math.floor(view.top/height)-3)
  const last=Math.min(rows.length,Math.ceil((view.top+view.h)/height)+3)
  const mounted=rows.slice(first,last)
  const image=useCovers(api,mounted.map(v=>v.id))
  const current=folder===-2?'失效候选':folder<0?'全部收藏':data.folders[folder]?.title
  const listed=folder===-2?null:folder<0?data.folders.reduce((n,f)=>n+(f.count??0),0):data.folders[folder].count
  const count=folder===-2?invalid:folder<0?data.rows.length:counts[folder]

  function top() {
    picker.list.current?.scrollTo(0,0)
    scroll(v=>({...v,top:0}))
  }
  function switchTo(i:number) {open(i);search('');select(new Set());top()}

  useEffect(()=>{
    if(data.done) return
    const timer=setInterval(async ()=>{
      if(picker.dragging.current) return
      clearInterval(timer)
      try {
        const batch=await api.favorites(data.rows.length)
        setData({...batch,rows:data.rows.concat(batch.rows)})
      } catch { setData({...data,error:'READ_FAILED',done:true}) }
    },data.folders.length?400:220)
    return ()=>clearInterval(timer)
  },[data])
  useEffect(()=>{
    const list=picker.list.current!
    const observer=new ResizeObserver(()=>scroll({h:list.clientHeight,top:list.scrollTop}))
    observer.observe(list)
    return ()=>observer.disconnect()
  },[])
  useEffect(()=>{
    if(details) panel.current?.showModal()
  },[details])
  useEffect(()=>{
    function key(e:KeyboardEvent) {
      if(details) return
      if(e.ctrlKey && e.code==='KeyF'){e.preventDefault();input.current?.select();return}
      if(e.target instanceof HTMLInputElement) {
        if(e.key==='Escape'){ search('');top();input.current?.blur() }
        return
      }
    }
    window.addEventListener('keydown',key)
    return ()=>window.removeEventListener('keydown',key)
  })

  return <main className="shelf">
    <aside className="rail flex flex-col">
      <Brand/>
      <button id="inbox" className="nav-item" aria-current={folder===-1?'page':undefined} onClick={()=>switchTo(-1)}>
        <GalleryVerticalEnd/><span>全部收藏</span><small>{data.rows.length}</small>
      </button>
      <button id="invalid" className="nav-item risk" aria-current={folder===-2?'page':undefined} onClick={()=>switchTo(-2)}>
        <CircleOff/><span>失效候选</span><small>{invalid}</small>
      </button>
      <h3>我的收藏夹　{data.folders.length || ''}</h3>
      <nav className="min-h-0 overflow-auto">
        {data.folders.map((f,i)=><button key={i} id={'folder-'+i} onClick={()=>switchTo(i)}
          aria-current={folder===i?'page':undefined} className="nav-item"
          title={f.title+' · 已读 '+counts[i]+' / 目录 '+(f.count??'—')}>
          <Folder n={i%4}/><span className="truncate">{f.title}</span>
          <small>{counts[i] || (data.done?'0':'…')}</small>
        </button>)}
      </nav>
      <div className="mt-auto"/>
      <div className="offline"><ShieldCheck size={17}/>真实收藏 · 只读</div>
    </aside>
    <section className="workspace">
      <header>
        <h1 title={current}><span className="truncate">{current}</span><small id="shown" data-count={rows.length}>{rows.length}</small></h1>
        <div className="search">
          <Search size={16}/>
          <input id="search" ref={input} value={query} placeholder="搜索标题、UP 主" onChange={e=>{search(e.target.value);top()}}/>
          {query ? <button id="clear-search" aria-label="清空搜索" onClick={()=>{search('');top()}}><X size={16}/></button>:<kbd>Ctrl F</kbd>}
        </div>
      </header>
      <SelectionBar ids={ids} picked={picked} update={select}>
        <span className="scope-hint">{folder===-2?'平台标记为失效 · 只读筛选':'仅选中当前结果，不修改收藏'}</span>
      </SelectionBar>
      <div className="rows" ref={picker.list} tabIndex={-1} {...picker.events}
        onScroll={e=>scroll({top:e.currentTarget.scrollTop,h:e.currentTarget.clientHeight})}>
        <div style={{height:height*rows.length,paddingTop:first*height}}>
          {mounted.map(v=><div className={'video '+(picked.has(v.id)?'picked':'')} key={v.id} data-video={v.id} style={{height}}>
            <div className="marquee-origin"/>
            <Tick id={'pick-'+v.id} label={'选择：'+v.title} on={picked.has(v.id)}
              click={e=>{if(!e.detail) picker.toggle(v.id,e.shiftKey)}}/>
            <div className="cover">
              {image(v.id)?<img alt="" src={image(v.id)!} draggable={false}/>:<ImageOff size={18}/>}
              {v.time && <span>{v.time}</span>}
            </div>
            <div className="description">
              <div className="title" title={v.title}>{v.title}</div>
              <div className="meta flex items-center gap-2">
                <span className="truncate">{v.uploader || 'UP 主未知'}</span>
                {v.invalid && <span className="invalid-mark">{v.bvid}</span>}
                {!v.available && <small>视频标识不可用</small>}
              </div>
            </div>
            <div className="marquee-origin filler"/>
            <div className="target" title={data.folders[v.folder].title}>
              <Folder n={v.folder%4} size={17}/><span className="truncate">{data.folders[v.folder].title}</span>
            </div>
            <button className="icon show-title" aria-label="完整标题与收藏夹" onClick={()=>show(v)}><ChevronRight size={17}/></button>
          </div>)}
        </div>
        {!rows.length && <div className="empty">{data.error?'此范围未取得数据':data.done?'没有匹配的视频':'正在读取收藏…'}</div>}
        {picker.rect && <div className="marquee" style={picker.rect}/>}
      </div>
      <footer>
        <div className="muted truncate" role="status">
          {data.error ? '读取未完成 · '+data.error : data.done?'已读取':'读取中'}　{count} 条
          {listed!=null && listed!==count && '　·　目录标称 '+listed+' 条'}
        </div>
        <div className="flex-1"/>
        <span className="muted">{rows.length?Math.floor(view.top/height)+1:0} – {Math.min(rows.length,Math.ceil((view.top+view.h)/height))} / {rows.length}</span>
        <button id="top" className="quiet" onClick={top}><ArrowUp size={16}/>回到顶部</button>
      </footer>
    </section>
    <dialog ref={panel} onClose={()=>show(undefined)}>
      {details && <>
        <button className="icon close-title" aria-label="关闭详情" onClick={()=>panel.current?.close()}><X size={18}/></button>
        {image(details.id) && <img src={image(details.id)!} alt="" className="poster"/>}
        <div className="full-title">{details.title}</div>
        <div>{details.uploader}　{details.time}</div>
        {details.invalid && <div className="invalid-mark">平台状态与失效占位标题一致 · {details.bvid}</div>}
        <div className="flex items-center gap-2"><Folder n={details.folder%4}/>{data.folders[details.folder].title}</div>
      </>}
    </dialog>
  </main>
}
