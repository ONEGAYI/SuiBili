import { useEffect, useState } from 'react'
import { ArrowLeft, Check, CheckCheck, ChevronRight, CircleCheck, CircleMinus, CircleX, ListChecks, Undo2 } from 'lucide-react'
import { Cover, Folder } from './Art'
import { Clock, Rail, Summary } from './Shared'
import { counts, type Active, type Apply } from './model'

const statuses = {
  restored: '已恢复原收藏', undone: '已撤销整理', applied: '模拟整理完成',
  expired: '提案已过期', rejected: '已拒绝提案', failed: '审批未完成', stale: '提案已失效'
}
interface Group { icon:React.ReactNode; title:string; ids:string[]; risk?:boolean; detail?:string }

function GroupRow({item,data}:{item:Group; data:Active}) {
  const {title,icon,risk,ids,detail} = item
  const [query,setQuery] = useState('')
  const matches = ids.filter(id=>[id,...data.videos[id]].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  return <details className={'group-row '+(risk?'danger':'')} open={risk}
    onToggle={e=>{ if (!e.currentTarget.open) setQuery('') }}>
    <summary>
      {icon}<span>{title}</span>{detail&&<small>{detail}</small>}
      <span className="flex-1"/><b>{ids.length} 条</b><ChevronRight className="caret" size={17}/>
    </summary>
    {ids.length>1 && !risk && <label className="find-in-group">
      <input type="search" value={query} onChange={e=>setQuery(e.target.value)} placeholder="搜索本组标题、UP 主"/>
      {query && <span>找到 {matches.length} 条 · 不改变核对范围</span>}
    </label>}
    {matches.map(id=><div key={id} className="receipt-row">
      <Cover id={id} time={data.videos[id][2]}/>
      <span>{data.videos[id][0]}</span>
      <small>{data.videos[id][1]}</small>
    </div>)}
    {!ids.length && <div className="receipt-row muted">暂无视频</div>}
  </details>
}

export function Review({data,apply}:{data:Active; apply:Apply}) {
  const {plan,source,folders,receipt} = data
  const api = window.pywebview.api
  const [ack,setAck] = useState(false)
  const [ready,setReady] = useState(false)
  useEffect(()=>{
    const timeout = setTimeout(()=>setReady(true),550)
    return ()=>clearTimeout(timeout)
  },[plan.id])
  const undo = !!plan.original
  const pending = plan.status === 'pending'
  const done = plan.status === 'applied'
  const success = done || plan.status==='restored' || plan.status==='undone'
  const items = receipt ?? plan.applied
  const n = counts(items)
  const risk = pending && !undo && n.remove>0
  const groups:Group[] = []
  if (pending) {
    if (n.remove) groups.push({
      icon: <CircleMinus size={22}/>, title: undo?'恢复被移除的收藏':'从'+source+'移除',
      risk, ids:items.filter(i=>i.action==='remove').map(i=>i.video)
    })
    for (const action of ['move','copy']) {
      folders.forEach((folder,i)=>{
        const ids = items.filter(op=>op.action===action && op.target===folder).map(op=>op.video)
        if (!ids.length) return
        const title = action==='copy' ? (undo?'撤掉副本 · ':'复制到 ') : (undo?'从此移回 · ':'移动到 ')
        groups.push({icon:<Folder n={i} size={24}/>, title:title+folder, ids,
          detail:!undo && action==='copy'?'保留原件':undefined})
      })
    }
  } else {
    for (const [folder,ids] of Object.entries(plan.library)) {
      groups.push({icon:<Folder n={folders.indexOf(folder)} size={24}/>, title:folder,ids})
    }
  }
  return <>
    <Rail data={data} items={items}>
      <div className="flow">
        <span><ListChecks/>整理清单</span>
        <span className={pending?'current':''}><CheckCheck/>{undo?'核对撤销':'核对变更'}</span>
        <span className={!pending?'current':''}>{success || pending ? <CircleCheck/> : <CircleX/>}整理结果</span>
      </div>
    </Rail>
    <section className="workspace verify">
      <header>
        <h1>{plan.status==='pending' ? undo?'撤销这次整理？':'核对 '+items.length+' 项变更' : statuses[plan.status]}</h1>
        {pending && <Clock deadline={plan.deadline}/>}
      </header>
      <div className="intro">
        {pending ? (undo?'移回原夹、撤掉副本并恢复移除项。只影响这份模拟收藏。':'展开各组查看最终清单。确认后仅修改模拟收藏。')
          : done?'已处理 '+items.length+' 项，未处理 '+(plan.changes.length-items.length)+' 项。展开收藏夹查看结果。'
          : success?'模拟收藏已恢复至整理前的状态。':'没有执行任何变更。'}
      </div>
      <div className="receipts">
        {groups.map(group=><GroupRow key={group.title} item={group} data={data}/>)}
      </div>
      <footer>
        {pending ? <>
          {risk ? <label className="danger ack"><input type="checkbox" id="ack" checked={ack} onChange={e=>setAck(e.target.checked)}/>
            确认移除这 {n.remove} 条模拟收藏</label>
            : undo?<span className="muted">恢复 {items.length} 项变更</span>:<Summary items={items}/>}
          <div className="flex-1"/>
          <button className="quiet" id="back" onClick={()=>apply(undo?api.reject:api.back)}>
            {!undo && <ArrowLeft size={16}/>}{undo?'拒绝撤销':'返回修改'}
          </button>
          <button className={'primary '+(risk?'destructive':'')} id="approve" disabled={!ready || (risk&&!ack)}
            onClick={()=>apply(()=>api.approve(ack))}><Check size={17}/>{undo?'确认撤销':'确认模拟执行'}</button>
        </> : <>
          <span className="muted">计划号　{plan.id.slice(0,8).toUpperCase()}</span>
          <div className="flex-1"/>
          {done && <button id="reverse" className="quiet" onClick={()=>apply(api.undo)}><Undo2 size={16}/>撤销本次整理</button>}
          <button id="done" className="primary" onClick={()=>api.done()}>完成</button>
        </>}
      </footer>
    </section>
  </>
}
