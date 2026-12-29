import { useEffect, useRef, useState } from 'react'
import { ArrowRight, LockKeyhole, Search, ShieldAlert, ShieldCheck, X } from 'lucide-react'
import { Brand } from './Art'
import { Clock, SelectionBar, Tick } from './Shared'
import { usePicker } from './usePicker'
import './approval.css'

const labels={move:'移动',copy:'复制',add:'加入',remove:'移除',cleanup:'清理失效'}
type Folder={name:string;visibility:string;id:string}
type Row={bvid:string;title:string;uploader:string;action:keyof typeof labels;
  source:Folder|null;target:Folder|null;reason:string;invalid:number|null}
type State={status:string;code?:string;error?:string;canReject?:boolean;id?:string;deadline?:number;rows?:Row[];
  enabled?:boolean;results?:string[]}
interface Bridge { proposal():Promise<State>; decline():Promise<State>; execute?(ids:number[]):Promise<State> }
const results:Record<string,string>={
  empty:'当前没有待核对的提案',blocked:'暂时无法核对', applied:'已执行并回读确认',rejected:'已拒绝这份提案',
  stale:'提案已失效，未执行',uncertain:'部分结果不确定，请先核对收藏',partial:'仅部分执行，请先核对收藏',
  expired:'提案已过期',running:'正在执行，请勿重复提交',failed:'未执行，请先检查错误'
}
const outcomes:Record<string,string>={not_sent:'未发送', skipped:'已跳过',applied:'已核实',uncertain:'待核实',copied:'仅完成复制'}

function name(folder:Folder | null){
  return folder && <span className="place"><bdi>{folder.name}</bdi> · {folder.visibility} · {folder.id}</span>
}

export function Approval(){
  const api=window.pywebview.api as unknown as Bridge
  const [state,update]=useState<State>()
  const [picked,pick]=useState(new Set<string>())
  const [busy,wait]=useState(false)
  const [expired,setExpired]=useState(false)
  const [original,remember]=useState<Row[]>([])
  const rows=state?.rows??original
  const pending=state?.status==='pending'
  const [query,search]=useState('')
  const input=useRef<HTMLInputElement>(null)
  const visible=rows.map((row,i)=>({row,id:String(i),i})).filter(({row})=>!pending ||
    [row.title,row.uploader,row.bvid,row.source?.name,row.target?.name,labels[row.action]].join(' ')
    .toLowerCase().includes(query.trim().toLowerCase()))
  const ids=visible.map(v=>v.id)
  const editing=pending && !busy && !expired
  const enabled=!!state?.enabled && !!api.execute
  const picker=usePicker(editing?ids:[],picked,pick)
  const selected=ids.filter(id=>picked.has(id)).length
  const removalCount=rows.filter((row,i)=>picked.has(String(i)) && ['remove','cleanup'].includes(row.action)).length
  const actionable=editing && enabled
  function filter(s:string){search(s);picker.list.current?.scrollTo(0,0)}
  useEffect(()=>{
    function key(e:KeyboardEvent) {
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
      <div className="security">{enabled?<ShieldAlert/>:<LockKeyhole/>}
        <strong>{enabled?'允许真实写入':'写入已关闭'}</strong>
        {enabled?'仅执行你勾选并在系统窗口确认的项目。':'当前仅核对提案，无法修改 B 站收藏。'}
      </div>
      <div className="mt-auto"/>
      <div className="offline"><ShieldCheck size={17}/>本机核对</div>
    </aside>
    <section className="workspace">
      <header><h1>{rows[0]?.action==='cleanup'?'清理失效收藏':'真实收藏核对'}<small>{rows.length||''}</small></h1>
        {pending && <div className="search"><Search size={16}/>
          <input id="search" ref={input} value={query} onChange={e=>filter(e.target.value)} placeholder="标题、BV 号、收藏夹"/>
          {query && <button id="clear-search" aria-label="清空搜索" onClick={()=>filter('')}><X size={16}/></button>}</div>}
        {pending && <Clock deadline={state!.deadline!}/>}</header>
      {pending?<SelectionBar ids={ids} picked={picked} update={pick} disabled={!editing}>
        {removalCount>0 && <span className="danger">将移除 {removalCount} 条</span>}
      </SelectionBar>:<div className="intro" id="outcome" data-status={state?.status}>
        {state ? results[state.status] : '正在复核视频和收藏夹…'}　{state?.code || state?.error}
      </div>}
      <div className="rows" tabIndex={-1} ref={picker.list} {...(editing?picker.events:{})}>
        {pending && !visible.length && <div className="empty">没有匹配的视频</div>}
        {visible.map(({row,i,id})=>{
          const danger=['cleanup','remove'].includes(row.action)
          return <div key={id} className={'intent '+(picked.has(id)&&pending?'picked':'')} data-video={pending?id:undefined}>
            {pending?<Tick id={'accept-'+id} label={'选择 '+row.bvid} on={picked.has(id)} disabled={busy||expired}
              click={e=>{if(!e.detail)picker.toggle(id,e.shiftKey)}}/>
              :<b>{outcomes[state?.results?.[i]??'']}</b>}
            {row.action==='cleanup' ? <div className="cleanup-row min-w-0">
              <div>
                <strong>{row.bvid}</strong>　<bdi>{row.uploader || 'UP 主未知'}</bdi>
                <div className="muted">来自 {name(row.source)}</div>
              </div>
              <div className="invalid-mark">平台失效标记 {row.invalid}</div>
              <span className="muted">提议理由：<bdi>{row.reason}</bdi></span>
            </div> : <div className="min-w-0">
              <strong>{row.title}</strong>
              <div className="muted"><bdi>{row.uploader}</bdi>　{row.bvid}</div>
              <div className="route"><b className={danger?'danger':''}>{labels[row.action]}</b>
                {name(row.source)}{row.source && row.target && <ArrowRight size={15}/>}{name(row.target)}</div>
              <div className="muted">提议理由：<bdi>{row.reason}</bdi></div>
            </div>}
            {pending && <div className="marquee-origin filler"/>}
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
        {pending&&<button id="execute" className="primary destructive" disabled={!actionable || !picked.size || selected!==picked.size}
          onClick={()=>run(()=>api.execute!([...picked].map(Number)))}>{enabled?'确认 '+picked.size+' 项…':'写入已关闭'}</button>}
      </footer>
    </section>
  </main>
}
