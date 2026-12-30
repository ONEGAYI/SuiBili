import { useEffect, useRef, useState } from 'react'
import { ArrowDown, ArrowRight, CircleCheck, LockKeyhole, Search, ShieldCheck, X, List, ListChecks, MoveRight, Copy, Plus, MinusCircle, Eraser, FolderPen, FolderX } from 'lucide-react'
import { Brand } from './Art'
import { Cover, useCovers } from './Cover'
import { FolderSummary, FolderIntent, FolderContents, type FolderReader, type FolderAction } from './FolderActions'
import { SelectionBar, Tick } from './Shared'
import { usePicker } from './usePicker'
import './approval.css'

const labels={move:'移动',copy:'复制',add:'加入',remove:'移除',cleanup:'清理失效'}
type Folder={name:string;visibility:string;id:string}
type VideoRow={bvid:string;title:string;uploader:string;time?:string;action:keyof typeof labels;
  source:Folder|null;target:Folder|null;reason:string;invalid:number|null}
type Row=(VideoRow|FolderAction)&{stale?:string}
type State={status:string;code?:string;error?:string;canReject?:boolean;id?:string;rows?:Row[];selected?:number[];edit?:number;
  enabled?:boolean;interactive?:boolean;results?:string[];canReload?:boolean}
interface Bridge extends FolderReader {
  proposal():Promise<State>
  decline():Promise<State>
  save_selection(ids:number[],serial:number):Promise<boolean>
  execute?(ids:number[]):Promise<State>
}
const results:Record<string,string>={
  empty:'当前没有待核对的提案',blocked:'暂时无法核对', applied:'已执行并回读确认',rejected:'已拒绝这份提案',
  stale:'所选建议已过时，未执行',uncertain:'部分结果不确定，请先核对收藏',partial:'仅部分执行，请先核对收藏',
  expired:'提案已过期',running:'正在执行，请勿重复提交',failed:'未执行，请先检查错误'
}
const outcomes:Record<string,string>={not_sent:'未发送', skipped:'已跳过',stale:'已过时',applied:'已核实',uncertain:'待核实',copied:'仅完成复制'}

function place(folder:Folder){
  return <div className="place"><bdi>{folder.name}</bdi><small>{folder.visibility} · {folder.id}</small></div>
}

const tabTypes={
  move:['移动',MoveRight], copy:['复制',Copy], add:['加入',Plus], remove:['移除收藏',MinusCircle],
  cleanup:['清理失效',Eraser],rename_folder:['重命名收藏夹',FolderPen],delete_folder:['删除收藏夹',FolderX],
} as const

const tabKey=(row:Row)=>'bvid' in row && row.target?row.action+'-'+row.target.id:row.action

function tabItems(rows:Row[],picked:Set<string>,pending:boolean) {
  const actions=new Map<string,{label:string;icon:typeof List;count:number;risk:boolean}>()
  for(const row of rows){
    const key=tabKey(row)
    const [name,icon]=tabTypes[row.action]
    const label='bvid' in row && row.target?name+'到 '+row.target.name:name
    const item=actions.get(key)
    if(item){item.count++;if(!row.stale)item.label=label}
    else actions.set(key,{label,icon,count:1,risk:['delete_folder','remove','cleanup'].includes(row.action)})
  }
  return [
    {key:'all',label:pending?'全部建议':'全部结果',icon:List,count:rows.length,risk:false},
    {key:'selected',label:pending?'已勾选':'已核实',icon:ListChecks,count:picked.size,risk:false},
    ...[...actions].map(([key,item])=>({key,...item}))
  ]
}

export function Approval(){
  const api=window.pywebview.api as unknown as Bridge
  const [state,update]=useState<State>()
  const [picked,pick]=useState(new Set<string>())
  const [busy,wait]=useState(false)
  const [saved,setSaved]=useState<'new'|'saving'|'saved'|'error'>('new')
  const edit=useRef(0)
  const last=useRef('')
  const [original,remember]=useState<Row[]>([])
  const [details,show]=useState<{row:FolderAction;index:number}>()
  const rows=state?.rows??original
  const pending=state?.status==='pending'
  const [query,search]=useState('')
  const input=useRef<HTMLInputElement>(null)
  const [tab,changeTab]=useState('all')
  // Keep hit targets in place until the pointer is released on the selected tab.
  const [held,holdRows]=useState<Set<string>>()
  const positions=useRef(new Map<string,number>())
  const marked=pending?picked:new Set((state?.results??[]).flatMap((outcome,i)=>outcome==='applied'?[String(i)]:[]))
  const tabs=tabItems(rows,marked,pending)
  const allRows=rows.map((row,i)=>({row,id:String(i),i}))
  const page=allRows.filter(({row,id})=>tab==='all'||(tab==='selected'?(held??marked).has(id):tabKey(row)===tab))
  const visible=page.filter(({row})=>!pending ||
    ('bvid' in row ? [row.title,row.uploader,row.bvid,row.source?.name,row.target?.name,labels[row.action]] :
      [row.source.name,row.newTitle,row.source.id,row.source.visibility])
      .join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  const ids=visible.filter(({row})=>!row.stale).map(v=>v.id)
  const editing=pending && !busy
  const enabled=!!(state?.interactive || state?.enabled) && !!api.execute
  const first=page[0]?.row
  const oneAction=first && page.every(({row})=>row.action===first.action)?first.action:null
  const folders=page.filter(({row})=>!('bvid' in row) && !row.stale)
  const pagePicks=folders.filter(({id})=>marked.has(id))
  const summary=(pagePicks.length?pagePicks:folders).map(({row})=>row as FolderAction)
  const scope=pagePicks.length?(pending?'本页已选':'本页已核实'):'当前页面'
  const deletions=allRows.flatMap(({row,id})=>row.action==='delete_folder' && picked.has(id)?[row]:[])
  const deleting=new Set(deletions.map(r=>r.source.id))
  const leaving=allRows.filter(({row,id})=>row.source && deleting.has(row.source.id) &&
    picked.has(id) && ['move','remove','cleanup'].includes(row.action)).length
  const affected=deletions.reduce((n,r)=>n+(r.count??0),0)-leaving
  const [near,setNear]=useState<string[]>([])
  const image=useCovers(api,near)
  const applied=state?.results?.filter(r=>r==='applied').length??0
  const skipped=state?.results?.filter(r=>r==='skipped').length??0
  const stale=pending?rows.filter(r=>r.stale).length:state?.results?.filter(r=>r==='stale').length??0
  const route=first && 'bvid' in first && page.every(({row})=>'bvid' in row && !row.stale && tabKey(row)===tabKey(first)&&
    row.source?.id===first.source?.id)?first:null
  const heading=!pending&&rows.length?'整理结果':tab==='selected'?'已勾选':oneAction==='delete_folder'?'删除收藏夹':
    oneAction==='rename_folder'?'重命名收藏夹':oneAction==='cleanup'?'清理失效收藏':
    tab!=='all'&&oneAction?tabTypes[oneAction][0]:'核对收藏'
  const picker=usePicker(editing?ids:[],picked,pick,undefined,holdRows)
  useEffect(()=>{
    const root=picker.list.current
    if(!root)return
    const seen=new Set<Element>()
    const observer=new IntersectionObserver(entries=>{
      for(const entry of entries){
        if(entry.isIntersecting)seen.add(entry.target)
        else seen.delete(entry.target)
      }
      setNear([...seen].map(el=>el.getAttribute('data-bv')!))
    },{root,rootMargin:'160px 0px'})
    root.querySelectorAll('[data-bv]').forEach(el=>observer.observe(el))
    return ()=>observer.disconnect()
  },[rows,query,pending,tab,ids.join(',')])
  const selected=ids.filter(id=>picked.has(id)).length
  const removalCount=rows.filter((row,i)=>picked.has(String(i)) && ['remove','cleanup'].includes(row.action)).length
  const actionable=editing && enabled && saved!=='error'
  function switchTo(key:string){
    if(busy)return
    if(!query)positions.current.set(tab,picker.list.current?.scrollTop??0)
    search('');changeTab(key);setNear([])
    requestAnimationFrame(()=>picker.list.current?.scrollTo(0,positions.current.get(key)??0))
  }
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
      if(res.canReload || res.status!=='pending'){
        pick(new Set());search('');changeTab('all');setNear([]);positions.current.clear()
        picker.list.current?.scrollTo(0,0)
      }
      if(res.canReload)remember([])
      if (res.rows) {
        remember(res.rows)
        const fresh=(res.selected??[]).filter(i=>res.rows![i] && !res.rows![i].stale).sort((a,b)=>a-b)
        edit.current=Math.max(edit.current,res.edit??0)
        last.current=fresh.join(',')
        pick(new Set(fresh.map(String)))
        setSaved(fresh.length?'saved':'new')
      }
      if (res.status!=='pending' || res.rows) update(res)
    }catch{update({status:'blocked',code:'请回查状态，不要重复提交。'})}
    finally{wait(false)}
  }
  useEffect(()=>{run(api.proposal)},[])
  useEffect(()=>{
    // One local save when a gesture settles, not one disk write per pointer move.
    if(!editing || held)return
    const current=[...picked].map(Number).sort((a,b)=>a-b)
    const key=current.join(',')
    if(key===last.current)return
    last.current=key
    const serial=++edit.current
    setSaved('saving')
    api.save_selection(current,serial).catch(()=>false).then(ok=>{
      if(serial===edit.current)setSaved(ok?'saved':'error')
    })
  },[picked,held,editing,api])

  return <main className="approval">
    <aside className="rail flex flex-col">
      <Brand/>
      {!!rows.length && <nav className="review-nav min-h-0 overflow-auto">
        <div role="tablist" aria-label="整理项目" aria-orientation="vertical">
          {tabs.map(({key,label,icon:Icon,count,risk},i)=><div key={key}>
            {i===2&&<div className="nav-label">按操作查看</div>}
            <button role="tab" id={'tab-'+key} aria-selected={tab===key} aria-controls="intent-list"
              aria-current={tab===key||undefined} className={'nav-item'+(risk?' risk':'')}
              title={label} disabled={busy} onClick={()=>switchTo(key)}
              onKeyDown={e=>{
                if(!['ArrowDown','ArrowUp','Home','End'].includes(e.key))return
                e.preventDefault()
                const pos=e.key==='Home'?0:e.key==='End'?tabs.length-1:(i+(e.key==='ArrowDown'?1:-1)+tabs.length)%tabs.length
                switchTo(tabs[pos].key)
                document.getElementById('tab-'+tabs[pos].key)?.focus()
              }}>
              <Icon/><bdi>{label}</bdi><small>{count}</small>
            </button>
          </div>)}
        </div>
        <div className="routes">
          {!!folders.length && oneAction && <FolderSummary rows={summary} scope={scope}/>}
          {route && <section>
            <h2 className={route.target?'':'danger'}>{labels[route.action]}<span>{page.length} 条</span></h2>
            {route.source && place(route.source)}
            {route.source && route.target && <ArrowDown size={16}/>}
            {route.target && place(route.target)}
          </section>}
        </div>
      </nav>}
      <div className="mt-auto"/>
      <div className="offline">{pending&&!enabled?<><LockKeyhole size={17}/>只读核对</>:
        <><ShieldCheck size={17}/>{pending?'由你确认执行':'本机审批台'}</>}</div>
    </aside>
    <section className="workspace">
      <header><h1>{heading}<small>{page.length||''}</small></h1>
        {pending && <div className="search"><Search size={16}/>
          <input id="search" ref={input} value={query} onChange={e=>filter(e.target.value)} placeholder={folders.length===page.length?'收藏夹名称、夹号':'标题、BV 号、收藏夹'}/>
          {query && <button id="clear-search" aria-label="清空搜索" onClick={()=>filter('')}><X size={16}/></button>}</div>}
        {pending && <div id="draft" aria-live="polite" data-saved={saved==='saved'} className={'draft '+saved}>
          {saved==='error'?'未保存，请重开':saved==='saving'?'保存中…':saved==='saved'?'勾选已保存':'本机草稿'}
          {!!stale&&<span>{stale} 项不可选</span>}
        </div>}</header>
      {pending?<SelectionBar ids={ids} picked={picked} update={pick} disabled={!editing} globalCount>
        {!!deletions.length?<span className="danger">删 {deletions.length} 个夹 · {leaving?'剩余 ':''}{affected} 条收藏</span>:
          removalCount>0 && <span className="danger">将移除 {removalCount} 条</span>}
      </SelectionBar>:<div className="intro" id="outcome" data-status={state?.status}>
        {state?.canReload?(state.code==='SESSION_BUSY'?'其他窗口正在处理或已更新草稿，请稍后重新核对。':
          'B 站暂时限流，未发送写入。请稍后重新核对，仍匹配的勾选会保留。'):state?.status==='applied'
          ? <><CircleCheck size={18}/>已核实 {applied} 项{skipped?'，跳过 '+skipped+' 项':''}{stale?'，建议过时 '+stale+' 项':''}</>
          : state ? results[state.status] : '正在读取视频和收藏夹…'}　{state?.code || state?.error}
      </div>}
      <div id="intent-list" role="tabpanel" aria-labelledby={'tab-'+tab} className="rows" tabIndex={-1} ref={picker.list} {...(editing?picker.events:{})}>
        {!!rows.length && !visible.length && <div className="empty">{tab==='selected'&&!query?(pending?'还没有勾选项目':'没有已核实项目'):'没有匹配的项目'}</div>}
        {visible.map(({row,i,id})=>{
          const danger=['cleanup','remove'].includes(row.action)
          const outcome=state?.results?.[i]??''
          const reason=row.stale || (outcome==='stale'?'核对时状态已变化，未执行':'')
          return <div key={id} className={'intent '+('bvid' in row?'':'folder-action ')+(reason?'stale':picked.has(id)&&pending?'picked':'')}
            onPointerDown={row.stale?e=>e.stopPropagation():undefined}
            data-video={pending&&!row.stale?id:undefined} data-bv={'bvid' in row&&!row.stale?row.bvid:undefined}>
            {pending?<Tick id={'accept-'+id} label={'选择 '+('bvid' in row?row.bvid:row.source.name)} on={picked.has(id)} disabled={busy||!!row.stale}
              click={e=>{if(!e.detail)picker.toggle(id,e.shiftKey)}}/>
              :<span className={'outcome '+outcome}>{outcomes[outcome]}</span>}
            {!('bvid' in row)?<FolderIntent row={row} index={i} stale={reason} show={()=>show({row,index:i})}/>:<>
            <Cover src={image(row.bvid)} time={row.time}/>
            <div className="intent-text">
              <strong><bdi>{row.action==='cleanup'?row.bvid:row.title}</bdi></strong>
              {reason && <div className="stale-reason">{reason}</div>}
              {(!row.stale || row.title!==row.bvid) && <div className="meta">
                <bdi>{row.uploader || 'UP 主未知'}</bdi>
                {row.action==='cleanup' ? <span className="invalid-mark">平台失效标记 {row.invalid}</span> : <span>{row.bvid}</span>}
              </div>}
              <div className="why">{reason&&'原理由：'}<bdi>{row.reason}</bdi></div>
            </div>
            {pending && <div className="marquee-origin filler"/>}
            {!route && <div className="route">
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
        <span className="muted">{busy?'正在处理，请稍候…':
          pending && picked.size>selected?<button className="review-link" onClick={()=>switchTo('selected')}>另选了 {picked.size-selected} 项 · 查看全部</button>:
          state?.id?'提案 '+state.id.slice(0,8).toUpperCase():''}</span>
        <div className="flex-1"/>
        {(pending||state?.canReject)&&<button id="decline" className="quiet" disabled={busy} onClick={()=>run(api.decline)}>拒绝提案</button>}
        {state?.canReload&&<button id="retry-load" className="primary" disabled={busy} onClick={()=>run(api.proposal)}>重新核对</button>}
        {pending&&<button id="execute" className={'primary'+(removalCount||deletions.length?' destructive':'')} disabled={!actionable || !picked.size}
          onClick={()=>run(()=>api.execute!([...picked].map(Number)))}>{busy?'处理中…':enabled?deletions.length&&deletions.length===picked.size?'删除 '+picked.size+' 个收藏夹…':'确认执行 '+picked.size+' 项…':'只读核对'}</button>}
      </footer>
    </section>
    {details && <FolderContents api={api} {...details} close={()=>show(undefined)}/>}
  </main>
}
