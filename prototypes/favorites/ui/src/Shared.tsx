import { useEffect, useState } from 'react'
import { AlarmClock, ArrowRight, Check, Copy, Minus, MinusCircle, ShieldCheck, MoveRight } from 'lucide-react'
import type { MouseEvent } from 'react'
import { Brand } from './Art'
import type { Active, Choice } from './model'
import { counts } from './model'
import { change, type PickMode } from './selection'

export function SelectionBar({ids,picked,update,children,disabled=false,globalCount=false}:{
  ids:string[];picked:Set<string>;update:(next:Set<string>)=>void;children:React.ReactNode;disabled?:boolean;globalCount?:boolean
}) {
  const n=ids.filter(id=>picked.has(id)).length
  const total=globalCount?picked.size:n
  const select=(mode:PickMode)=>update(change(picked,ids,mode))
  const blocked=disabled||!ids.length
  return <div className={'tools '+(total?'active':'')} role="toolbar" aria-label="选择当前列表">
    <Tick id="all" label="全选或取消当前结果" on={n>0 && n===ids.length}
      mixed={n>0 && n<ids.length} disabled={blocked} click={()=>select(n===ids.length?'clear':'all')}/>
    <button disabled={blocked} id="select-all" onClick={()=>select('all')}>{globalCount?'全选本页':'全选'}</button>
    <button disabled={blocked} id="invert" onClick={()=>select('invert')}>反选</button>
    <button disabled={disabled||!n} id="clear" onClick={()=>select('clear')}>取消选择</button>
    <span className="picked-count" id="picked" aria-live="polite" data-count={total}>{globalCount?'共选':'已选'} {total} 项</span>
    <div className="flex-1"/>
    {children}
  </div>
}

export function Tick({ id, label, on, mixed, click, disabled }: {
  id: string; label: string; on: boolean; mixed?: boolean; disabled?: boolean
  click: (e:MouseEvent<HTMLButtonElement>)=>void
}) {
  return <button className="check" role="checkbox" aria-label={label} id={id} title={label}
    aria-checked={mixed ? 'mixed' : on} onClick={click} disabled={disabled}>
    <span>{mixed ? <Minus/> : on ? <Check/> : null}</span>
  </button>
}

export function Clock({deadline}:{deadline:number}) {
  const [now, setNow] = useState(()=>Date.now())
  useEffect(()=>{
    const handle = setInterval(()=>setNow(Date.now()), 500)
    return ()=>clearInterval(handle)
  },[])
  const left = Math.max(0, deadline - Math.floor(now/1000))
  return <div title="剩余核对时间，超时自动失效" className={'timer '+(left<60?'warn':'')}>
    <AlarmClock size={17}/>{new Date(left*1000).toISOString().slice(14,19)}
  </div>
}

export function Summary({items}:{items:Choice[]}) {
  const n = counts(items)
  return <div className="summary flex items-center">
    <span title="从原夹移到目标夹"><MoveRight/>移动 <b>{n.move}</b></span>
    <span title="复制到目标夹并保留原收藏"><Copy/>复制 <b>{n.copy}</b></span>
    <span className={n.remove?'danger':''}><MinusCircle/>移除 <b>{n.remove}</b></span>
  </div>
}

export function Rail({data, items, children, tips}:{data:Active, items:Choice[], children:React.ReactNode, tips?:React.ReactNode}) {
  const before = data.plan.library[data.source].length
  const n = counts(items)
  const after = data.plan.original ? Object.keys(data.videos).length : before - n.move - n.remove
  const pending = data.plan.status === 'pending'
  return <aside className="rail flex flex-col">
    <Brand/>
    <nav className="min-h-0 overflow-auto">{children}</nav>
    <div className="mt-auto"/>
    <div className="balance">
      <div className="flex items-center gap-1.5">{data.source}</div>
      <div className="flex items-center gap-2">
        {pending && <><b>{before}</b><ArrowRight size={17}/></>}<strong>{pending ? after : before}</strong>
        <small>条</small>
      </div>
      <div className="meter"><div style={{width: (pending ? after : before) / Object.keys(data.videos).length*100+'%'}}/></div>
    </div>
    <div className="offline" title="仅使用模拟收藏，不会改动 B 站账号"><ShieldCheck size={16}/>离线演练<span className="flex-1"/>{tips}</div>
  </aside>
}
