import { useEffect, useMemo, useRef, useState } from 'react'
import { ArrowUp, ChevronRight, CircleOff, FolderOpen, GalleryVerticalEnd, LockKeyhole, Pause, Play, Search, ShieldCheck, X } from 'lucide-react'
import { Cover, useCovers, type CoverReader } from './Cover'
import { Brand, Folder } from './Art'
import { SelectionBar, Tick } from './Shared'
import { usePicker } from './usePicker'
import './library.css'

type Video = {id:string; title:string; uploader:string; time:string; folder:number; available:boolean; invalid?:boolean; bvid?:string}
type Entry = {
  title:string; count:number|null; visibility:'public'|'private'|null
  state:'unread'|'reading'|'complete'|'paused'|'failed'; error:string
}
type Feed = {folders:Entry[]; rows:Video[]; done:boolean; error:string}
type Request = {serial:number; slot:number|null; retry:boolean}
interface Reader extends CoverReader {
  favorites(offset:number, request:Request|null):Promise<Feed>
}
const height=96
const directory=-3, invalidOnly=-2, inbox=-1
const errors:Record<string,string>={
  RATE_LIMITED:'平台限流，稍后再试',
  LOGIN_REQUIRED:'请登录后重新打开预览',
  SESSION_EXPIRED:'登录已失效，请重新登录',
  ACCESS_DENIED:'没有读取收藏夹的权限',
  NETWORK_TIMEOUT:'读取超时',
  NETWORK_ERROR:'网络连接失败',
  INVALID_CURSOR:'续读位置已失效，请重新打开预览',
  READ_FAILED:'无法连接预览窗口，请重新打开'
}
const privacy=(f:Entry)=>f.visibility==='public'?'公开':f.visibility==='private'?'私密':'公开性未知'
const title=(f:Entry)=>f.title || '未命名收藏夹'

export function Library() {
  const api=window.pywebview.api as unknown as Reader
  const [data,setData]=useState<Feed>({folders:[],rows:[],done:false,error:''})
  const [query,search]=useState('')
  const [folder,open]=useState(directory)
  const [request,send]=useState<Request|null>(null)
  const serial=useRef(0)
  const offset=useRef(0)
  const [picked,select]=useState(new Set<string>())
  const [details,show]=useState<Video>()
  const [view,scroll]=useState({top:0,h:650})
  const input=useRef<HTMLInputElement>(null)
  const panel=useRef<HTMLDialogElement>(null)
  const listing=folder===directory
  const entry=data.folders[folder]
  const term=query.trim().toLowerCase()
  const {counts,invalid}=useMemo(()=>{
    const counts=Array<number>(data.folders.length).fill(0)
    let invalid=0
    for(const row of data.rows) {
      counts[row.folder]++
      if(row.invalid) invalid++
    }
    return {counts,invalid}
  },[data.rows,data.folders.length])
  const entries=data.folders.map((f,i)=>({f,i})).filter(({f})=>!listing || title(f).toLowerCase().includes(term))
  const rows=useMemo(()=>folder===directory?[]:data.rows.filter(item=>
    (folder===invalidOnly ? item.invalid : folder===inbox || item.folder===folder) &&
    (!term || (item.title+' '+item.uploader).toLowerCase().includes(term))
  ),[data.rows,folder,term])
  const ids=useMemo(()=>rows.map(i=>i.id),[rows])
  const picker=usePicker(ids,picked,select,height)
  const first=Math.max(0,Math.floor(view.top/height)-3)
  const last=Math.min(rows.length,Math.ceil((view.top+view.h)/height)+3)
  const mounted=rows.slice(first,last)
  const image=useCovers(api,mounted.map(v=>v.id),85)
  const current=listing?'收藏夹目录':folder===invalidOnly?'失效候选':folder===inbox?'已读收藏':title(entry)
  const shown=listing?entries.length:rows.length
  const count=folder===invalidOnly?invalid:folder===inbox?data.rows.length:counts[folder]
  const failure=data.error || entry?.error
  const reading=entry?.state==='reading', paused=entry?.state==='paused'
  const retry=entry?.state==='failed' || (data.error==='RATE_LIMITED' && entry && entry.state!=='complete')
  const status=failure ? errors[failure] || ('读取未完成 · '+failure)
    : listing ? data.done?'打开收藏夹后才会读取其中的视频':'正在读取目录…'
    : folder===invalidOnly ? '仅筛选已读视频中被平台标记的失效候选'
    : folder===inbox ? '已读 '+data.rows.length+' 条 · 同一视频跨夹分别计数'
    : (reading?'读取中':paused?'已暂停':'已读')+' · '+count+' 条'
  const empty=listing ? term?'没有匹配的收藏夹':data.done?'暂无收藏夹':'正在读取目录…'
    : term ? '已读内容中没有匹配的视频'
    : folder<0 && !data.rows.length ? '先打开一个收藏夹，这里就会显示已读内容'
    : folder===invalidOnly ? '已读内容中没有失效候选'
    : paused?'已暂停读取':reading || entry?.state==='unread'?'正在读取收藏…':'收藏夹中没有视频'

  function top() {
    picker.list.current?.scrollTo(0,0)
    scroll(v=>({...v,top:0}))
  }
  function read(slot:number|null,retry=false) {
    send({slot,serial:++serial.current,retry})
  }
  function switchTo(i:number) {
    if(i===folder) return
    open(i);search('');select(new Set());top()
    read(i<0?null:i)
  }

  useEffect(()=>{
    let timer:number|undefined
    let stale=false
    const generation=serial.current
    async function update(action:Request|null=null) {
      if(!picker.dragging.current || action) {
        try {
          const batch=await api.favorites(offset.current,action)
          if(stale || serial.current!==generation) return
          offset.current+=batch.rows.length
          setData(old=>({...batch,rows:batch.rows.length?old.rows.concat(batch.rows):old.rows}))
          if(batch.done) return
        } catch {
          if(!stale && serial.current===generation) setData(old=>({...old,error:'READ_FAILED',done:true}))
          return
        }
      }
      timer=window.setTimeout(update,240)
    }
    void update(request)
    return ()=>{stale=true;clearTimeout(timer)}
  },[request])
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
      <button id="directory" className="nav-item" aria-current={listing?'page':undefined} onClick={()=>switchTo(directory)}>
        <FolderOpen/><span>收藏夹目录</span><small>{data.folders.length}</small>
      </button>
      <button id="inbox" className="nav-item" aria-current={folder===inbox?'page':undefined} onClick={()=>switchTo(inbox)}>
        <GalleryVerticalEnd/><span>已读收藏</span><small>{data.rows.length}</small>
      </button>
      <button id="invalid" className="nav-item risk" aria-current={folder===invalidOnly?'page':undefined} onClick={()=>switchTo(invalidOnly)}>
        <CircleOff/><span>失效候选</span><small>{invalid}</small>
      </button>
      <h3>快速打开</h3>
      <nav className="min-h-0 overflow-auto">
        {data.folders.map((f,i)=><button key={i} id={'folder-'+i} onClick={()=>switchTo(i)}
          aria-current={folder===i?'page':undefined} className="nav-item"
          title={title(f)+' · '+privacy(f)+' · 已读 '+counts[i]+' / 目录 '+(f.count??'—')}>
          <Folder n={i%4}/><span className="truncate">{title(f)}</span>
          {f.visibility==='private' && <LockKeyhole className="privacy" aria-label="私密"/>}
          <small>{f.state==='unread'?f.count??'—':counts[i]}</small>
        </button>)}
      </nav>
      <div className="mt-auto"/>
      <div className="offline"><ShieldCheck size={17}/>真实收藏 · 只读</div>
    </aside>
    <section className="workspace">
      <header>
        <h1 title={current}><span className="truncate">{current}</span><small id="shown" data-count={shown}>{shown}</small></h1>
        <div className="search">
          <Search size={16}/>
          <input id="search" ref={input} value={query} placeholder={listing?'搜索收藏夹':'搜索标题、UP 主'} onChange={e=>{search(e.target.value);top()}}/>
          {query ? <button id="clear-search" aria-label="清空搜索" onClick={()=>{search('');top()}}><X size={16}/></button>:<kbd>Ctrl F</kbd>}
        </div>
      </header>
      {!listing && <SelectionBar ids={ids} picked={picked} update={select}>
        <span className="scope-hint">{entry?privacy(entry)+'收藏夹 · 只读':'仅选中当前结果，不修改收藏'}</span>
      </SelectionBar>}
      <div className="rows" ref={picker.list} tabIndex={-1} {...picker.events}
        onScroll={e=>scroll({top:e.currentTarget.scrollTop,h:e.currentTarget.clientHeight})}>
        {listing?<div className="directory-grid">
          {entries.map(({f,i})=><button className="folder-card" key={i} id={'open-'+i}
            title={title(f)+' · '+privacy(f)} onClick={()=>switchTo(i)}>
            <Folder n={i%4} size={33}/>
            <span className="folder-info">
              <strong className="truncate">{title(f)}</strong>
              <span className="muted truncate">{privacy(f)} · {f.count==null?'数量未知':f.count+' 条'}
                {f.state!=='unread' && (' · '+(f.state==='paused'?'已暂停':f.state==='failed'?'未读完':'已读 '+counts[i]))}
              </span>
            </span>
            <ChevronRight size={16}/>
          </button>)}
        </div>:<div style={{height:height*rows.length,paddingTop:first*height}}>
          {mounted.map(v=><div className={'video '+(picked.has(v.id)?'picked':'')} key={v.id} data-video={v.id} style={{height}}>
            <div className="marquee-origin"/>
            <Tick id={'pick-'+v.id} label={'选择：'+v.title} on={picked.has(v.id)}
              click={e=>{if(!e.detail) picker.toggle(v.id,e.shiftKey)}}/>
            <Cover src={image(v.id)} time={v.time}/>
            <div className="description">
              <div className="title" title={v.title}>{v.title}</div>
              <div className="meta flex items-center gap-2">
                <span className="truncate">{v.uploader || 'UP 主未知'}</span>
                {v.invalid && <span className="invalid-mark">{v.bvid}</span>}
                {!v.available && <small>视频标识不可用</small>}
              </div>
            </div>
            <div className="marquee-origin filler"/>
            <div className="target" title={title(data.folders[v.folder])}>
              <Folder n={v.folder%4} size={17}/><span className="truncate">{title(data.folders[v.folder])}</span>
            </div>
            <button className="icon show-title" aria-label="完整标题与收藏夹" onClick={()=>show(v)}><ChevronRight size={17}/></button>
          </div>)}
        </div>}
        {!shown && <div className="empty">
          {failure?'未能取得此范围的内容':empty}
          {!listing && !data.rows.length && folder<0 && <button onClick={()=>switchTo(directory)}>查看收藏夹</button>}
        </div>}
        {picker.rect && <div className="marquee" style={picker.rect}/>}
      </div>
      <footer>
        <div className={'read-status muted '+(failure?'warn':'')} role="status" title={failure || status}>
          <span className="truncate">{status}</span>
          {entry?.count!=null && entry.count!==count &&
            <span className="truncate">{failure && '已读 '+count+' 条 · '}目录标称 {entry.count} 条</span>}
        </div>
        {reading && <button className="quiet" id="pause" onClick={()=>read(null)}><Pause size={15}/>暂停读取</button>}
        {(paused || retry) && <button className="quiet" id="resume" onClick={()=>read(folder,true)}>
          <Play size={15}/>{retry?'重试':'继续读取'}
        </button>}
        <div className="flex-1"/>
        {!!rows.length && <span className="muted range">{Math.floor(view.top/height)+1} – {Math.min(rows.length,Math.ceil((view.top+view.h)/height))} / {rows.length}</span>}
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
        <div className="flex items-center gap-2"><Folder n={details.folder%4}/>{title(data.folders[details.folder])}</div>
      </>}
    </dialog>
  </main>
}
