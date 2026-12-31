import { useEffect, useRef, useState, type ReactNode } from 'react'
import { AlertTriangle, ChevronRight, X } from 'lucide-react'
import { dangerous, editOptions, labels, type Folder, type impact, type Method, type Row, type Target, type VideoRow } from './approvalModel'
import type { FolderAction } from './FolderActions'

function location(folder:Folder){
  return folder.name+'（'+folder.visibility+' · '+folder.id+'）'
}

function destination(target:Target){
  return target.title+'（'+(target.visibility?target.visibility+' · ':'')+target.id+'）'
}

export function suggested(row:Row,targets:Target[]){
  if(!('bvid' in row) || !row.original)return null
  const {action,target}=row.original
  if(action===row.action && (target??null)===(row.target?Number(row.target.id):null))return null
  const before=targets.find(t=>Number(t.id)===target)
  return labels[action]+(target?'到 '+(before?destination(before):'收藏夹 '+target):'')
}

function ReviewDialog({title,close,children,buttons}:{
  title:string;close:()=>void;children:ReactNode;buttons:ReactNode
}){
  const dialog=useRef<HTMLDialogElement>(null)
  useEffect(()=>{dialog.current!.showModal()},[])
  return <dialog ref={dialog} className="review-dialog" aria-labelledby="review-title" onClose={close}>
    <div className="dialog-title">
      <h2 id="review-title">{title}</h2>
      <button className="icon" onClick={close} aria-label="关闭"><X size={19}/></button>
    </div>
    <div className="dialog-body">{children}</div>
    <div className="dialog-actions">
      <button className="quiet" onClick={close}>返回</button>{buttons}
    </div>
  </dialog>
}

export function DeclineDialog({close,confirm}:{close:()=>void;confirm:()=>void}){
  return <ReviewDialog title="拒绝这份提案？" close={close} buttons={
    <button id="confirm-decline" className="primary destructive" onClick={confirm}>确认拒绝</button>}>
    拒绝会结束整份提案，所有建议都不会执行。想稍后继续核对，只需返回审批中心。
  </ReviewDialog>
}

export function ReviseDialog({rows,targets,ids,close,save}:{
  rows:Row[];targets:Target[];ids:number[];close:()=>void
  save:(indices:number[],action:Method|null,target:number|null)=>void
}){
  const {indices,methods,targets:options}=editOptions(rows,ids,targets)
  const [action,method]=useState<Method|null>(null)
  const [target,choose]=useState<number|null>(null)
  const videos=indices.map(i=>rows[i] as VideoRow)
  const changed=videos.filter(v=>(action && action!==v.action) || (target && target!==Number(v.target?.id)))
  const next=options.find(t=>Number(t.id)===target)
  return <ReviewDialog title={videos.length===1?'调整建议':'调整 '+videos.length+' 条建议'} close={close}
    buttons={<button id="save-revision" className="primary" disabled={!changed.length}
      onClick={()=>save(indices,action,target)}>保存并重新核对</button>}>
    {!!methods.length && <>
      <h3>操作方式</h3>
      <div className="review-switch" role="group" aria-label="操作方式">
        <button aria-pressed={!action} onClick={()=>method(null)}>保持不变</button>
        {methods.map(m=><button key={m} id={'as-'+m} aria-pressed={action===m} onClick={()=>method(m)}>{labels[m]}</button>)}
      </div>
      {action && <p>{action==='move'?'移动成功后会从来源夹移除。':'复制会保留来源夹中的收藏。'}</p>}
    </>}
    <h3><label htmlFor="edit-target">目标收藏夹</label></h3>
    {options.length?<select id="edit-target" value={target??''}
      onChange={e=>choose(e.target.value?Number(e.target.value):null)}>
      <option value="">保持当前去向</option>
      {options.map(t=><option key={t.id} value={t.id}>{destination(t)}</option>)}
    </select>:<p>没有共同可用的去向，请按原行分别调整。</p>}
    {next && <p>新的去向：<bdi>{destination(next)}</bdi></p>}
    <h3>调整范围 · {changed.length} 条会改变</h3>
    {videos.map((v,i)=><div className="review-entry" key={indices[i]}>
      <strong>{indices[i]+1}. <bdi>{v.title}</bdi></strong>
      <p>{v.bvid}{v.source && <> · 来自 <bdi>{location(v.source)}</bdi></>}</p>
      <div>{labels[v.action]}到 <bdi>{v.target && location(v.target)}</bdi></div>
      <p><bdi>{v.reason}</bdi></p>
    </div>)}
  </ReviewDialog>
}

export function Confirmation({rows,targets,plan,web,close,openMembers,confirm}:{
  rows:Row[];targets:Target[];plan:ReturnType<typeof impact>;web:boolean;close:()=>void
  openMembers:(row:FolderAction,index:number)=>void;confirm:(verified:number[])=>void
}){
  const {indices,deletions,removals}=plan
  const [confirmed,check]=useState(new Set<number>())
  const counts=new Map<Row['action'],number>()
  for(const index of indices){
    const key=rows[index].action
    counts.set(key,(counts.get(key)??0)+1)
  }
  const verified=deletions.filter(d=>confirmed.has(d.index)).map(d=>d.index)
  const allowed=!web || verified.length===deletions.length
  return <ReviewDialog title={'核对所选 '+indices.length+' 项'} close={close} buttons={
    <button id="confirm-execute" className={'primary'+(removals||deletions.length?' destructive':'')}
      disabled={!allowed} onClick={()=>confirm(verified)}>{!web?'继续系统确认':!allowed?
        '还需确认 '+(deletions.length-verified.length)+' 个夹':'确认执行 '+indices.length+' 项'}</button>}>
    <div className="review-counts">
      {[...counts].map(([key,count])=><span key={key} className={['remove','cleanup','delete_folder'].includes(key)?'danger':''}>
        {labels[key]} <b>{count}</b></span>)}
    </div>
    <p>将修改当前 B 站账号的真实收藏。未勾选的建议不会执行。</p>
    {!!removals && <div className="review-warning"><AlertTriangle size={17}/>
      将直接移除 {removals} 条收藏关系，移除后不保证能恢复。</div>}
    {deletions.map(({index,row,remaining,removed})=><section className="delete-check" key={index}>
      <strong>删除整夹 · <bdi>{row.source.name}</bdi></strong>
      <div>{row.source.visibility} · 夹号 {row.source.id} · 现有 {row.count} 条</div>
      <p>{removed?'先移出 '+removed+' 条，':''}预计剩余 <b>{remaining??'未知'}</b> 条收藏关系将随夹移除。
        不删除作品，不影响其他夹。无法在这里撤销。</p>
      {!!row.unlistedCount && <p>其中 {row.unlistedCount} 条仅能核实编号。</p>}
      {!!row.count && <button className="member-link" onClick={()=>openMembers(row,index)}>
        查看全部 {row.count} 条成员<ChevronRight size={16}/></button>}
      {web && <label>
        <input type="checkbox" id={'confirm-folder-'+index} checked={confirmed.has(index)} onChange={e=>{
          const next=new Set(confirmed)
          if(e.target.checked)next.add(index)
          else next.delete(index)
          check(next)
        }}/>
        确认删除此夹及其中剩余收藏关系
      </label>}
    </section>)}
    {deletions.length<indices.length && <h3>{deletions.length?'其余变更':'逐项核对'} · {indices.length-deletions.length} 项</h3>}
    {indices.map(index=>{
      const row=rows[index]
      if(row.action==='delete_folder')return null
      const before=suggested(row,targets)
      return <div className="review-entry" key={index}>
        <strong>{index+1}. <bdi>{'bvid' in row?row.title:row.source.name}</bdi></strong>
        {'bvid' in row && <p>{row.bvid}{row.source && <> · 来自 <bdi>{location(row.source)}</bdi></>}</p>}
        {before && <p>原建议：<bdi>{before}</bdi></p>}
        <div className={dangerous(row)?'danger':'final-action'}>
          {before && '调整为：'}{labels[row.action]}
          {'bvid' in row?row.target && <>到 <bdi>{location(row.target)}</bdi></>:<> · <bdi>{location(row.source)}</bdi> → <bdi>{row.newTitle}</bdi></>}
        </div>
        <p><bdi>{row.reason}</bdi></p>
      </div>
    })}
  </ReviewDialog>
}
