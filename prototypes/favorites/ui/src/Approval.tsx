import { useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowDown, ArrowRight, ChevronDown, ChevronLeft, CircleCheck, Copy, Eraser, FolderPen, FolderX, List,
  ListChecks, LockKeyhole, MinusCircle, MoveRight, Plus, Search, ShieldCheck, SlidersHorizontal, X,
} from 'lucide-react'
import { Brand } from './Art'
import { Cover, useCovers } from './Cover'
import { FolderSummary, FolderIntent, FolderContents, type FolderAction } from './FolderActions'
import { SelectionBar, Tick } from './Shared'
import { usePicker } from './usePicker'
import { change } from './selection'
import { api as post } from './management/api'
import { noReadback, reconciliation } from './management/model'
import {
  byDestination, dangerous, editable, impact, labels, restored, reviewReply, saveInOrder, suggested, tabKey, webBridge,
  type Bridge, type Folder, type ReviewOp, type Row, type State,
} from './approvalModel'
import { Confirmation, DeclineDialog, ReviseDialog } from './ApprovalDialogs'
import './approval.css'

const results:Record<string,string>={
  empty:'当前没有待核对的提案',blocked:'暂时无法核对', applied:'已执行并回读确认',rejected:'已拒绝这份提案',
  stale:'所选建议已过时，未执行',uncertain:'部分结果不确定，请先核对收藏',partial:'仅部分执行，请先核对收藏',
  expired:'提案已过期',running:'正在执行，离开页面后仍可回查',failed:'执行未完成，请核对逐项结果',
  unknown:'未收到执行结果，请先查询状态，不要重复提交。',
  awaiting_review:'原提案仍待审。请重新核对后再决定是否执行。',
}
const outcomes:Record<string,string>={
  not_sent:'未发送',skipped:'未选',stale:'已过时',applied:'已核实',uncertain:'待核实',copied:'仅完成复制',failed:'失败',
}
const problems:Record<string,string>={
  SESSION_BUSY:'其他窗口正在处理或已更新草稿，请重新核对。',
  RATE_LIMITED:'B 站暂时限流，未发送写入。请稍后重新核对，仍匹配的勾选会保留。',
  INVALID_REQUEST:'提案已变化或建议冲突，请重新核对。',
  ACCESS_DENIED:'无法访问此提案，请返回检查账号与浏览器授权。',
  LOGIN_REQUIRED:'请先登录，再重新核对。',
  SESSION_EXPIRED:'登录已过期，请先重新验证。',
}
const icons={
  move:MoveRight,copy:Copy,add:Plus,remove:MinusCircle,cleanup:Eraser,rename_folder:FolderPen,delete_folder:FolderX,
}
const groupName=(row:Row)=>'bvid' in row && row.target?labels[row.action]+'到 '+row.target.name:
  row.action==='remove'?'移除收藏':labels[row.action]

function place(folder:Folder){
  return <div className="place"><bdi>{folder.name}</bdi><small>{folder.visibility} · {folder.id}</small></div>
}

function VideoTitle({title}:{title:string}){
  const [expanded,set]=useState(false)
  if(title.length<=28)return <strong><bdi>{title}</bdi></strong>
  return <button className="video-title" aria-expanded={expanded} onClick={()=>set(!expanded)}
    title={expanded?'收起标题':'展开完整标题'}><strong><bdi>{title}</bdi></strong><ChevronDown size={15}/></button>
}

export function WebApproval({id,onBack}:{id:string;onBack:()=>void}){
  const bridge=useMemo(()=>webBridge(id,post),[id])
  return <Approval key={id} bridge={bridge} onBack={onBack}/>
}

export function Approval({bridge,onBack}:{bridge?:Bridge;onBack?:()=>void}={}){
  const api=bridge??(window.pywebview.api as unknown as Bridge)
  const web=!!onBack
  const [state,update]=useState<State>()
  const [rows,remember]=useState<Row[]>([])
  const [picked,pick]=useState(new Set<string>())
  const [busy,wait]=useState(false)
  const lock=useRef(false)
  const [saved,setSaved]=useState<'new'|'saving'|'saved'|'error'>('new')
  const save=useRef(saveInOrder(api.save_selection))
  const generation=useRef(0)
  const last=useRef('')
  const [details,show]=useState<{row:FolderAction;index:number}>()
  const [dialog,open]=useState<number[]|'confirm'|'decline'>()
  const pending=state?.status==='pending'
  const targets=state?.targets??[]
  const [query,search]=useState('')
  const input=useRef<HTMLInputElement>(null)
  const [tab,changeTab]=useState('all')
  const [narrow,resize]=useState(()=>matchMedia('(max-width:759px)').matches)
  const [grouped,group]=useState(true)
  const [expanded,expand]=useState(new Set<string>())
  const byGroup=narrow && grouped && tab==='all'
  const positions=useRef(new Map<string,number>())
  // Keep hit targets in place until the pointer is released on the selected tab.
  const [held,holdRows]=useState<Set<string>>()
  const marked=pending?picked:new Set((state?.results??[]).flatMap((outcome,i)=>outcome==='applied'?[String(i)]:[]))
  const groups=useMemo(()=>byDestination(rows),[rows])
  const tabs=[
    {key:'all',label:pending?'全部建议':'全部结果',icon:List,count:rows.length,risk:false},
    {key:'selected',label:pending?'已勾选':'已核实',icon:ListChecks,count:marked.size,risk:false},
    ...[...groups].map(([key,indices])=>{
      const row=rows[indices.find(i=>!rows[i].stale)??indices[0]]
      return {key,label:groupName(row),icon:icons[row.action],count:indices.length,risk:dangerous(row)}
    }),
  ]
  const page=rows.map((row,i)=>({row,id:String(i),i})).filter(({row,id})=>
    tab==='all'||(tab==='selected'?(held??marked).has(id):tabKey(row)===tab))
  const term=query.trim().toLowerCase()
  const visible=page.filter(({row})=>!pending || !term ||
    ('bvid' in row ? [row.title,row.uploader,row.bvid,row.source?.name,row.target?.name,row.target?.id,labels[row.action]] :
      [row.source.name,row.newTitle,row.source.id,row.source.visibility,labels[row.action]])
      .join(' ').toLowerCase().includes(term))
  const ids=visible.filter(({row})=>!row.stale).map(v=>v.id)
  const editing=pending && !busy && saved!=='error'
  const enabled=!!(state?.interactive || state?.enabled) && !!api.execute
  const first=page[0]?.row
  const oneAction=first && page.every(({row})=>row.action===first.action)?first.action:null
  const folders=page.filter(({row})=>!('bvid' in row) && !row.stale)
  const pagePicks=folders.filter(({id})=>marked.has(id))
  const summary=(pagePicks.length?pagePicks:folders).map(({row})=>row as FolderAction)
  const scope=pagePicks.length?(pending?'本页已选':'本页已核实'):'当前页面'
  const plan=impact(rows,picked)
  const {indices,deletions,removals}=plan
  const selection=indices.join(',')
  const settled=!held && saved!=='saving' && saved!=='error' && selection===last.current
  const actionable=editing && enabled && settled && indices.length===picked.size && deletions.every(d=>d.remaining!==null)
  const editableIds=visible.filter(({row,id})=>picked.has(id) && editable(row)).map(v=>v.i)
  const canRevise=enabled && !!api.revise && !!state?.targets
  const [near,setNear]=useState<string[]>([])
  const image=useCovers(api,web && pending && !settled?[]:near)
  const applied=state?.results?.filter(r=>r==='applied').length??0
  const skipped=state?.results?.filter(r=>r==='skipped').length??0
  const stale=pending?rows.filter(r=>r.stale).length:state?.results?.filter(r=>r==='stale').length??0
  const route=!narrow && first && 'bvid' in first && page.every(({row})=>'bvid' in row && !row.stale && tabKey(row)===tabKey(first)&&
    row.source?.id===first.source?.id)?first:null
  const heading=state?.status==='running'?'执行进度':!pending&&(rows.length||state?.results)?'整理结果':
    tab==='selected'?'已勾选':oneAction==='delete_folder'?'删除收藏夹':
    oneAction==='rename_folder'?'重命名收藏夹':oneAction==='cleanup'?'清理失效收藏':
    tab!=='all'&&oneAction?labels[oneAction]:'核对收藏'
  const picker=usePicker(editing && !byGroup?ids:[],picked,pick,undefined,holdRows)
  useEffect(()=>{
    const media=matchMedia('(max-width:759px)')
    function changed(){resize(media.matches);changeTab('all')}
    media.addEventListener('change',changed)
    return ()=>media.removeEventListener('change',changed)
  },[])
  useEffect(()=>{
    const root=picker.list.current
    if(!root)return
    const seen=new Set<Element>()
    const observer=new IntersectionObserver(entries=>{
      for(const entry of entries){
        if(entry.isIntersecting)seen.add(entry.target)
        else seen.delete(entry.target)
      }
      setNear([...new Set([...seen].map(el=>el.getAttribute('data-bv')!))])
    },{root,rootMargin:'160px 0px'})
    root.querySelectorAll('[data-bv]').forEach(el=>observer.observe(el))
    return ()=>observer.disconnect()
  },[rows,query,pending,tab,byGroup,expanded,ids.join(',')])
  const selected=ids.filter(id=>picked.has(id)).length
  function switchTo(key:string){
    if(busy)return
    if(!query)positions.current.set(byGroup?'groups':tab,picker.list.current?.scrollTop??0)
    search('');changeTab(key==='groups'?'all':key);group(key==='groups');setNear([])
    requestAnimationFrame(()=>picker.list.current?.scrollTo(0,positions.current.get(key)??0))
  }
  function filter(s:string){search(s);picker.list.current?.scrollTo(0,0)}
  useEffect(()=>{
    function key(e:KeyboardEvent) {
      if(details || dialog)return
      if(e.ctrlKey && e.code==='KeyF'){e.preventDefault();input.current?.select()}
      if(e.target===input.current && e.key==='Escape'){filter('');input.current?.blur()}
    }
    window.addEventListener('keydown',key)
    return ()=>window.removeEventListener('keydown',key)
  })

  async function run(op:()=>Promise<State>,kind:ReviewOp='open',revised:number[]=[]){
    if(lock.current)return
    lock.current=true
    open(undefined)
    if(kind!=='status')wait(true)
    try{
      const res=reviewReply(kind,await op())
      if(!res)return
      if(res.canReload || kind==='revise' || (kind==='decision' && res.status!=='pending')){
        pick(new Set());search('');changeTab('all');setNear([]);positions.current.clear()
        picker.list.current?.scrollTo(0,0)
      }
      if(res.status==='blocked'||res.status==='awaiting_review')remember([])
      if(res.rows){
        remember(res.rows)
        const fresh=restored(res.rows,res.selected)
        ++generation.current
        save.current=saveInOrder(api.save_selection,res.edit)
        last.current=[...fresh].map(Number).sort((a,b)=>a-b).join(',')
        pick(fresh)
        setSaved(fresh.size?'saved':'new')
        if(kind==='revise'){
          // An unselected edit must stay visible without silently opting it in.
          group(false)
          changeTab(revised.every(i=>fresh.has(String(i)))?'selected':'all')
          const index=revised[0]
          requestAnimationFrame(()=>picker.list.current?.querySelector('[data-row="'+index+'"]')?.scrollIntoView({block:'center'}))
        }
      }
      update(prev=>({...res,targets:res.targets??prev?.targets}))
    }catch(error){
      remember([])
      const code=error instanceof Error?error.message:''
      const uncertain=kind==='decision'||kind==='status'||kind==='reconcile'
      update(prev=>({status:uncertain?'unknown':'blocked',id:prev?.id,
        code:Object.hasOwn(problems,code)?code:undefined,canReload:!uncertain}))
    }finally{lock.current=false;wait(false)}
  }
  useEffect(()=>{run(api.proposal)},[api])
  useEffect(()=>{
    if(state?.status!=='running' || !api.status)return
    const timer=setTimeout(()=>run(api.status!,'status'),1400)
    return ()=>clearTimeout(timer)
  },[state,api])
  useEffect(()=>{
    // One local save when a gesture settles, not one disk write per pointer move.
    if(!editing || held || selection===last.current)return
    last.current=selection
    setSaved('saving')
    const edit=++generation.current
    save.current(indices).then(ok=>{
      if(edit===generation.current)setSaved(ok?'saved':'error')
    })
  },[selection,editing,held])

  function confirm(verified:number[]){
    if(!actionable || !indices.length)return
    run(()=>web?api.execute!(indices,verified):api.execute!(indices),'decision')
  }
  function request(){
    if(web || indices.some(i=>suggested(rows[i],targets)))open('confirm')
    else confirm([]) // Windows still requires the system prompt, including one prompt per deletion.
  }
  function decline(){run(api.decline,'decision')}
  const close=()=>open(undefined)
  const current=byGroup?'groups':tab
  const back=onBack && <button id="review-back" className="quiet" aria-label="返回审批中心"
    disabled={pending && saved==='saving'} onClick={onBack}>
    <ChevronLeft size={19}/>{!narrow && '审批中心'}
  </button>
  const risk=!!(removals||deletions.length)
  const readback=state&&reconciliation(state)
  const remaining=deletions.reduce((sum,d)=>sum+(d.remaining??0),0)
  const code=state?.code || state?.error
  function entry({row,id,i}:typeof visible[number]){
    const outcome=state?.results?.[i]??''
    const reason=row.stale || (outcome==='stale'?'核对时状态已变化，未执行':'')
    const before=suggested(row,targets)
    return <div key={id} className={'intent '+('bvid' in row?'':'folder-action ')+(reason?'stale':picked.has(id)&&pending?'picked':'')}
      onPointerDown={row.stale?e=>e.stopPropagation():undefined}
      data-row={id} data-video={pending&&!row.stale?id:undefined} data-bv={'bvid' in row&&!row.stale?row.bvid:undefined}>
      {pending?<Tick id={'accept-'+id} label={'选择第 '+(i+1)+' 项 '+('bvid' in row?row.bvid:row.source.name)} on={picked.has(id)}
        disabled={!editing||!!row.stale} click={e=>{if(narrow||!e.detail)picker.toggle(id,e.shiftKey)}}/>
        :<span className={'outcome '+outcome}>{outcomes[outcome]??(state?.status==='running'?'处理中':'')}</span>}
      {!('bvid' in row)?<FolderIntent row={row} index={i} stale={reason} receipt={!pending}
        disabled={busy || (web && pending && !settled)} show={()=>show({row,index:i})}/>:<>
        <Cover src={image(row.bvid)} time={row.time}/>
        <div className="intent-text">
          <VideoTitle title={row.action==='cleanup'?row.bvid:row.title}/>
          {reason && <div className="stale-reason">{reason}</div>}
          {(!row.stale || row.title!==row.bvid) && <div className="meta">
            <bdi>{row.uploader || 'UP 主未知'}</bdi>
            {row.action==='cleanup' ? <span className="invalid-mark">平台失效标记 {row.invalid}</span> : <span>{row.bvid}</span>}
          </div>}
          <div className="why">{reason&&'原理由：'}<bdi>{row.reason}</bdi></div>
          {before && <div className="original-action">原建议：<bdi>{before}</bdi></div>}
        </div>
        {pending && <div className="marquee-origin filler"/>}
        {(!route||before) && <div className="route">
          <b className={dangerous(row)?'danger':''}>{outcome==='copied'?'仅复制':
            (before?(narrow?'现为':'调整为：'):'')+labels[row.action]}</b>
          <div>
            {row.source && <bdi title={row.source.visibility+' · '+row.source.id}>{row.source.name}</bdi>}
            {row.source && row.target && <ArrowRight size={14}/>}
            {row.target && <bdi title={row.target.visibility+' · '+row.target.id}>{row.target.name}</bdi>}
          </div>
        </div>}
        {pending && canRevise && editable(row) && <button className="edit-row" id={'revise-'+id}
          aria-label={'调整第 '+(i+1)+' 项'} title="调整去向或方式" disabled={!actionable}
          onClick={()=>open([i])}><SlidersHorizontal size={16}/>{narrow && '调整'}</button>}
      </>}
      {!('bvid' in row)&&pending && <div className="marquee-origin filler"/>}
    </div>
  }
  function mobileGroups(){
    const hits=new Map(visible.map(v=>[v.i,v]))
    return [...groups].map(([key,all])=>{
      const items=all.flatMap(i=>hits.has(i)?[hits.get(i)!]:[])
      if(!items.length)return null
      const row=items.find(v=>!v.row.stale)?.row??items[0].row
      const Icon=icons[row.action]
      const eligible=items.filter(v=>!v.row.stale).map(v=>v.id)
      const checked=eligible.filter(id=>marked.has(id)).length
      const allChecked=!!checked&&checked===eligible.length
      const shown=expanded.has(key)
      const caution=row.action==='delete_folder'?'整夹及剩余收藏关系将删除':
        dangerous(row)?'移除后不保证恢复':''
      return <section className="mobile-group" key={key}>
        <div className="group-head">
          {pending && <Tick id={'pick-'+key} label={'选择整组 '+groupName(row)}
            on={allChecked} mixed={!allChecked && checked>0} disabled={!editing || !eligible.length}
            click={()=>pick(change(picked,eligible,allChecked?'clear':'all'))}/>}
          <button className={dangerous(row)?'group-name risk':'group-name'} id={'group-'+key}
            aria-expanded={shown} onClick={()=>expand(change(expanded,[key],'invert'))}>
            <Icon size={18}/>
            <span><strong><bdi>{groupName(row)}</bdi></strong>
              <small>{checked?(pending?'已选 ':'已核实 ')+checked+' / ':''}{items.length} 项
                {'bvid' in row && row.target && <> · {row.target.visibility} · 夹号 {row.target.id}</>}
                {items.length>eligible.length?' · '+(items.length-eligible.length)+' 项不可选':''}
                {pending && caution && <span> · {caution}</span>}
              </small>
            </span>
            <ChevronDown size={18}/>
          </button>
        </div>
        {shown && items.map(entry)}
      </section>
    })
  }
  return <main className="approval">
    {!narrow && <aside className="rail flex flex-col">
      <Brand/>
      {back}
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
    </aside>}
    <section className="workspace">
      <header>
        {narrow && back}
        <h1>{narrow && pending?'核对收藏':heading}<small>{narrow?'':page.length||''}</small></h1>
        {pending && <div className="search"><Search size={16}/>
          <input id="search" ref={input} value={query} onChange={e=>filter(e.target.value)} aria-label="搜索当前列表"
            placeholder={folders.length===page.length?'收藏夹名称、夹号':'标题、BV 号、收藏夹'}/>
          {query && <button id="clear-search" aria-label="清空搜索" onClick={()=>filter('')}><X size={16}/></button>}</div>}
        {pending && <div id="draft" aria-live="polite" data-saved={saved==='saved' && settled} className={'draft '+saved}>
          {saved==='error'?'未保存，请重开':saved==='saving'?'保存中…':saved==='saved'?'勾选已保存':'本机草稿'}
          {!!stale&&<span>{stale} 项不可选</span>}
        </div>}
      </header>
      {narrow && !!rows.length && <div role="tablist" aria-label="整理项目" className="review-switch mobile-tabs">
        {[{key:'groups',label:'按分组',count:groups.size},...tabs.slice(0,2)].map(({key,label,count})=>
          <button role="tab" key={key} id={'tab-'+key} aria-selected={current===key} aria-controls="intent-list"
            disabled={busy} onClick={()=>switchTo(key)}>{label} <span>{count}</span></button>)}
      </div>}
      {pending?!byGroup && <SelectionBar ids={ids} picked={picked} update={pick} disabled={!editing} globalCount>
        {canRevise && !!editableIds.length && <button id="revise-visible" disabled={!actionable}
          onClick={()=>open(editableIds)}><SlidersHorizontal/>调整 {editableIds.length} 项</button>}
        {!narrow && !!removals && <span className="danger">移除 {removals} 条</span>}
        {!narrow && !!deletions.length && <span className="danger">删 {deletions.length} 个夹 ·
          {deletions.some(d=>d.remaining===null)?' 数量未核齐':' 剩余 '+remaining+' 条收藏'}</span>}
      </SelectionBar>:<div className="intro" id="outcome" role="status" data-status={state?.status}>
        {state?.status==='applied'
          ? <><CircleCheck size={18}/>已核实 {applied} 项{skipped?'，跳过 '+skipped+' 项':''}{stale?'，建议过时 '+stale+' 项':''}</>
          : !state?'正在读取视频和收藏夹…':readback==='unavailable'?'旧版回执 · 结果未知':state.status==='blocked' && code && problems[code]?
            problems[code]:results[state.status]??'请返回查看提案状态。'}
        {code && !problems[code] && <span>{code}</span>}
      </div>}
      <div id="intent-list" role="tabpanel" aria-labelledby={rows.length?'tab-'+current:undefined}
        className="rows" tabIndex={-1} ref={picker.list} {...(editing&&!narrow?picker.events:{})}>
        {!!rows.length && !visible.length && <div className="empty">{tab==='selected'&&!query?(pending?'还没有勾选项目':'没有已核实项目'):'没有匹配的项目'}</div>}
        {byGroup?mobileGroups():visible.map(entry)}
        {picker.rect && <div className="marquee" style={picker.rect}/>}
        {!rows.length && state?.results && web && <div className="review-empty">
          {readback==='unavailable'?noReadback:'返回审批中心，按提案编号查看逐项明细。'}
        </div>}
      </div>
      <footer>
        {narrow && pending?<button className="review-link" onClick={()=>switchTo('selected')} disabled={busy}>
          <strong>共选 {picked.size} 项</strong>
          {risk && <span className="danger">{removals?'移除 '+removals+' 条 ':''}{deletions.length?'删 '+deletions.length+' 夹':''}</span>}
        </button>:<span className="muted">{busy?'正在处理，请稍候…':
          pending && picked.size>selected?<button className="review-link" onClick={()=>switchTo('selected')}>另选了 {picked.size-selected} 项 · 查看全部</button>:
          state?.id?<span className="review-id" title={state.id}>提案 {state.id}</span>:''}</span>}
        <div className="flex-1"/>
        {(pending||state?.canReject)&&<button id="decline" className="quiet" disabled={busy || (pending && !settled)}
          onClick={()=>web?open('decline'):decline()}>拒绝提案</button>}
        {state?.canReload&&<button id="retry-load" className="primary" disabled={busy} onClick={()=>run(api.proposal)}>重新核对</button>}
        {readback==='available' && api.reconcile && <button id="reconcile" className="primary" disabled={busy}
          onClick={()=>run(api.reconcile!,'reconcile')}>核对结果</button>}
        {state?.status==='unknown'&&api.status&&<button id="retry-status" className="primary" disabled={busy}
          onClick={()=>run(api.status!,'status')}>查询状态</button>}
        {pending&&<button id="execute" className={'primary'+(risk?' destructive':'')} disabled={!actionable || !picked.size}
          onClick={request}>{busy?'处理中…':!enabled?'只读核对':web?'核对 '+picked.size+' 项':
            deletions.length&&deletions.length===picked.size?'删除 '+picked.size+' 个收藏夹…':'确认执行 '+picked.size+' 项…'}</button>}
      </footer>
    </section>
    {Array.isArray(dialog) && <ReviseDialog rows={rows} targets={targets} ids={dialog} close={close}
      save={(ids,action,target)=>run(()=>api.revise!(ids,action,target),'revise',ids)}/>}
    {dialog==='decline' && <DeclineDialog close={close} confirm={decline}/>}
    {dialog==='confirm' && <Confirmation rows={rows} targets={targets} plan={plan} web={web} close={close}
      openMembers={(row,index)=>show({row,index})} confirm={confirm}/>}
    {details && <FolderContents api={api} {...details} receipt={!pending} close={()=>show(undefined)}/>}
  </main>
}
