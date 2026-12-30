import { useEffect, useRef, useState } from 'react'
import { ArrowDown, ArrowRight, CircleCheck, LockKeyhole, Search, ShieldCheck, X } from 'lucide-react'
import { Brand } from './Art'
import { Cover, useCovers } from './Cover'
import { FolderSummary, FolderIntent, FolderContents, type FolderReader, type FolderAction } from './FolderActions'
import { Clock, SelectionBar, Tick } from './Shared'
import { usePicker } from './usePicker'
import './approval.css'

const labels={move:'移动',copy:'复制',add:'加入',remove:'移除',cleanup:'清理失效'}
type Folder={name:string;visibility:string;id:string}
type VideoRow={bvid:string;title:string;uploader:string;time?:string;action:keyof typeof labels;
  source:Folder|null;target:Folder|null;reason:string;invalid:number|null}
type Row=VideoRow|FolderAction
type State={status:string;code?:string;error?:string;canReject?:boolean;id?:string;deadline?:number;rows?:Row[];
  enabled?:boolean;interactive?:boolean;results?:string[];canReload?:boolean}
interface Bridge extends FolderReader { proposal():Promise<State>; decline():Promise<State>; execute?(ids:number[]):Promise<State> }
const results:Record<string,string>={
  empty:'当前没有待核对的提案',blocked:'暂时无法核对', applied:'已执行并回读确认',rejected:'已拒绝这份提案',
  stale:'提案已失效，未执行',uncertain:'部分结果不确定，请先核对收藏',partial:'仅部分执行，请先核对收藏',
  expired:'提案已过期',running:'正在执行，请勿重复提交',failed:'未执行，请先检查错误'
}
const outcomes:Record<string,string>={not_sent:'未发送', skipped:'已跳过',applied:'已核实',uncertain:'待核实',copied:'仅完成复制'}

function place(folder:Folder){
  return <div className="place"><bdi>{folder.name}</bdi><small>{folder.visibility} · {folder.id}</small></div>
}

function routes(rows:VideoRow[]) {
  const map=new Map<string,{row:VideoRow;count:number}>()
  for(const row of rows){
    const key=[row.action,row.source?.id,row.target?.id].join(':')
    const item=map.get(key)
    if(item) item.count++
    else map.set(key,{row,count:1})
  }
  return [...map.values()]
}

export function Approval(){
  const api=window.pywebview.api as unknown as Bridge
  const [state,update]=useState<State>()
  const [picked,pick]=useState(new Set<string>())
  const [busy,wait]=useState(false)
  const [expired,setExpired]=useState(false)
  const [original,remember]=useState<Row[]>([])
  const [details,show]=useState<{row:FolderAction;index:number}>()
  const rows=state?.rows??original
  const pending=state?.status==='pending'
  const [query,search]=useState('')
  const input=useRef<HTMLInputElement>(null)
  const visible=rows.map((row,i)=>({row,id:String(i),i})).filter(({row})=>!pending ||
    ('bvid' in row ? [row.title,row.uploader,row.bvid,row.source?.name,row.target?.name,labels[row.action]] :
      [row.source.name,row.newTitle,row.source.id,row.source.visibility])
      .join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  const ids=visible.map(v=>v.id)
  const editing=pending && !busy && !expired
  const enabled=!!(state?.interactive || state?.enabled) && !!api.execute
  const folders=rows.filter((r):r is FolderAction=>!('bvid' in r))
  const deleting=folders[0]?.action==='delete_folder'
  const affected=deleting?folders.reduce((n,f,i)=>picked.has(String(i))?n+f.count:n,0):0
  const groups=routes(rows.filter((r):r is VideoRow=>'bvid' in r))
  const image=useCovers(api,visible.flatMap(({row})=>'bvid' in row?[row.bvid]:[]))
  const applied=state?.results?.filter(r=>r==='applied').length??0
  const scope=pending && picked.size ? '当前所选' : !pending && applied ? '已核实' : '整份提案'
  const summary=folders.filter((_,i)=>pending ? !picked.size||picked.has(String(i)) : !applied||state?.results?.[i]==='applied')
  const skipped=state?.results?.filter(r=>r==='skipped').length??0
  const picker=usePicker(editing?ids:[],picked,pick)
  const selected=ids.filter(id=>picked.has(id)).length
  const removalCount=rows.filter((row,i)=>picked.has(String(i)) && ['remove','cleanup'].includes(row.action)).length
  const actionable=editing && enabled
  function filter(s:string){search(s);picker.list.current?.scrollTo(0,0)}
  useEffect(()=>{
    function key(e:KeyboardEvent) {
      if(details)return
      if(e.ctrlKey && e.code==='KeyF'){e.preventDefault();input.current?.select()}
      if(e.target===input.current && e.key==='Escape'){filter('');input.current?.blur()}
    }
    window.addEventListener('keydown',key)
    return ()=>window.removeEventListener('keydown',key)
  })

  async function run(op:()=>Promise<State>){
    wait(true)
    try{
      const res=await op()
      if(res.canReload){remember([]);pick(new Set());search('')}
      if (res.rows) remember(res.rows)
      if (res.status!=='pending' || res.rows) update(res)
    }catch{update({status:'blocked',code:'请回查状态，不要重复提交。'})}
    finally{wait(false)}
  }
  useEffect(()=>{run(api.proposal)},[])
  useEffect(()=>{
    if(!pending || !state?.deadline)return
    const timer=setTimeout(()=>setExpired(true),Math.max(0,state.deadline*1000-Date.now()))
    return ()=>clearTimeout(timer)
  },[state])

  return <main className="approval">
    <aside className="rail flex flex-col">
      <Brand/>
      <div className="routes min-h-0 overflow-auto">
        {!!folders.length && <FolderSummary rows={summary} scope={scope}/>}
        {groups.map(({row,count},i)=><section key={i}>
          <h2 className={row.target?'':'danger'}>{labels[row.action]}<span>{count} 条</span></h2>
          {row.source && place(row.source)}
          {row.source && row.target && <ArrowDown size={16}/>}
          {row.target && place(row.target)}
        </section>)}
      </div>
      <div className="mt-auto"/>
      <div className="offline">{pending&&!enabled?<><LockKeyhole size={17}/>只读核对</>:
        <><ShieldCheck size={17}/>{pending?'由你确认执行':'本机审批台'}</>}</div>
    </aside>
    <section className="workspace">
      <header><h1>{!pending&&rows.length?'整理结果':deleting?'删除收藏夹':folders.length?'重命名收藏夹':rows[0]?.action==='cleanup'?'清理失效收藏':'核对收藏'}<small>{rows.length||''}</small></h1>
        {pending && <div className="search"><Search size={16}/>
          <input id="search" ref={input} value={query} onChange={e=>filter(e.target.value)} placeholder={folders.length?'收藏夹名称、夹号':'标题、BV 号、收藏夹'}/>
          {query && <button id="clear-search" aria-label="清空搜索" onClick={()=>filter('')}><X size={16}/></button>}</div>}
        {pending && <Clock deadline={state!.deadline!}/>}</header>
      {pending?<SelectionBar ids={ids} picked={picked} update={pick} disabled={!editing}>
        {removalCount>0 && <span className="danger">将移除 {removalCount} 条</span>}
        {deleting && picked.size>0 && <span className="danger">影响 {affected} 条收藏</span>}
      </SelectionBar>:<div className="intro" id="outcome" data-status={state?.status}>
        {state?.canReload?'B 站暂时限流，未发送写入。请稍后重新核对原提案。':state?.status==='applied'
          ? <><CircleCheck size={18}/>已核实 {applied} 项{skipped?'，跳过 '+skipped+' 项':''}</>
          : state ? results[state.status] : '正在读取视频和收藏夹…'}　{state?.code || state?.error}
      </div>}
      <div className="rows" tabIndex={-1} ref={picker.list} {...(editing?picker.events:{})}>
        {pending && !visible.length && <div className="empty">{folders.length?'没有匹配的收藏夹':'没有匹配的视频'}</div>}
        {visible.map(({row,i,id})=>{
          const danger=['cleanup','remove'].includes(row.action)
          const outcome=state?.results?.[i]??''
          return <div key={id} className={'intent '+('bvid' in row?'':'folder-action ')+(picked.has(id)&&pending?'picked':'')} data-video={pending?id:undefined}>
            {pending?<Tick id={'accept-'+id} label={'选择 '+('bvid' in row?row.bvid:row.source.name)} on={picked.has(id)} disabled={busy||expired}
              click={e=>{if(!e.detail)picker.toggle(id,e.shiftKey)}}/>
              :<span className={'outcome '+outcome}>{outcomes[outcome]}</span>}
            {!('bvid' in row)?<FolderIntent row={row} index={i} show={()=>show({row,index:i})}/>:<>
            <Cover src={image(row.bvid)} time={row.time}/>
            <div className="intent-text">
              <strong><bdi>{row.action==='cleanup'?row.bvid:row.title}</bdi></strong>
              <div className="meta">
                <bdi>{row.uploader || 'UP 主未知'}</bdi>
                {row.action==='cleanup' ? <span className="invalid-mark">平台失效标记 {row.invalid}</span> : <span>{row.bvid}</span>}
              </div>
              <div className="why"><bdi>{row.reason}</bdi></div>
            </div>
            {pending && <div className="marquee-origin filler"/>}
            {groups.length>1 && <div className="route">
              <b className={danger?'danger':''}>{labels[row.action]}</b>
              <div>
                {row.source && <bdi title={row.source.visibility+' · '+row.source.id}>{row.source.name}</bdi>}
                {row.source && row.target && <ArrowRight size={14}/>}
                {row.target && <bdi title={row.target.visibility+' · '+row.target.id}>{row.target.name}</bdi>}
              </div>
            </div>}
            </>}
            {!('bvid' in row)&&pending && <div className="marquee-origin filler"/>}
          </div>
        })}
        {picker.rect && <div className="marquee" style={picker.rect}/>}
      </div>
      <footer>
        <span className="muted">{busy?'正在处理，请稍候…':expired && pending?'已过期，未执行':
          pending && picked.size>selected?'另有 '+(picked.size-selected)+' 项已选，清空搜索可核对':
          state?.id?'提案 '+state.id.slice(0,8).toUpperCase():''}</span>
        <div className="flex-1"/>
        {(pending||state?.canReject)&&<button className="quiet" disabled={busy} onClick={()=>run(api.decline)}>拒绝提案</button>}
        {state?.canReload&&<button id="retry-load" className="primary" disabled={busy} onClick={()=>run(api.proposal)}>重新核对</button>}
        {pending&&<button id="execute" className={'primary'+(removalCount||deleting?' destructive':'')} disabled={!actionable || !picked.size || selected!==picked.size}
          onClick={()=>run(()=>api.execute!([...picked].map(Number)))}>{busy?'处理中…':enabled?deleting?'删除 '+picked.size+' 个收藏夹…':'确认执行 '+picked.size+' 项…':'只读核对'}</button>}
      </footer>
    </section>
    {details && <FolderContents api={api} {...details} close={()=>show(undefined)}/>}
  </main>
}
