import { useEffect, useRef, useState } from 'react'
import { ArrowRight, ChevronLeft, ChevronRight, Folder, FolderPen, FolderX, LockKeyhole, Search, X } from 'lucide-react'
import { Cover, useCovers, type CoverReader } from './Cover'

export type FolderAction = {
  action:'rename_folder'|'delete_folder'
  source:{id:string;name:string;visibility:string}
  newTitle:string|null
  count:number|null
  invalidCount:number
  unlistedCount:number
  reason:string
}
interface Page {
  items:{id:string;title:string;label:string;uploader:string;invalid:boolean;time?:string}[]
  total:number
  pages:number
}
export interface FolderReader extends CoverReader {
  folder_contents(index:number,page:number,query:string):Promise<Page>
}

export function FolderSummary({rows,scope}: {rows:FolderAction[];scope:string}) {
  const deleting=rows[0].action==='delete_folder'
  const total=rows.reduce((n,r)=>n+(r.count??0),0)
  const invalid=rows.reduce((n,r)=>n+r.invalidCount,0)
  const Icon=deleting?FolderX:FolderPen
  return <section className="folder-summary">
    <h2 className={deleting?'danger':''}><Icon size={18}/>{scope}</h2>
    <p><strong>{rows.length}</strong> 个收藏夹</p>
    <p><strong>{total}</strong> 条收藏</p>
    {!!invalid && <div>含 {invalid} 条失效视频</div>}
    <div>{deleting?'删除整夹及夹内的收藏关系。不删除作品，不影响其他收藏夹。':'改名会保留原有收藏、公开性、简介和封面。'}</div>
  </section>
}

export function FolderIntent({row,index,stale,show,disabled,receipt}: {
  row:FolderAction;index:number;stale:string;show:()=>void;disabled:boolean;receipt:boolean
}) {
  const deleting=row.action==='delete_folder'
  const Icon=deleting?FolderX:FolderPen
  return <>
    <Icon className={deleting?'danger':'rename-icon'} size={22}/>
    <div className="intent-text">
      <div className="folder-name">
        {deleting && <span className="danger text-[13px]">删除整夹</span>}
        <strong><bdi>{row.source.name}</bdi></strong>
        {row.newTitle && <><ArrowRight size={17}/><strong className="replacement"><bdi>{row.newTitle}</bdi></strong></>}
      </div>
      <div className="meta">
        <span>{row.source.visibility==='私密' && <LockKeyhole size={12}/>}{row.source.visibility} · {row.source.id}</span>
        {row.count!==null && <span>{row.count} 条收藏</span>}
        {!!row.invalidCount && <span className="invalid-mark">含 {row.invalidCount} 条失效</span>}
        {!!row.unlistedCount && <span className="invalid-mark">{row.unlistedCount} 条仅有编号</span>}
      </div>
      {stale && <div className="stale-reason">{stale}</div>}
      <div className="why">{stale&&'原理由：'}<bdi>{row.reason}</bdi></div>
    </div>
    {deleting && row.count!==null && (row.count?
      <button id={'contents-'+index} className="show-members" disabled={disabled} onClick={show}>
        {receipt?'查看原清单':'查看内容'}<ChevronRight size={15}/></button>:
      <span className="muted empty-folder">空收藏夹</span>)}
  </>
}

export function FolderContents({api,index,row,close,receipt}:{
  api:FolderReader;index:number;row:FolderAction;close:()=>void;receipt:boolean
}){
  const dialog=useRef<HTMLDialogElement>(null)
  const input=useRef<HTMLInputElement>(null)
  const [query,search]=useState('')
  const [page,go]=useState(0)
  const [result,set]=useState<Page>()
  const [failed,fail]=useState(false)
  const image=useCovers(api,result?.items.map(x=>x.id)??[])
  useEffect(()=>{dialog.current!.showModal()},[])
  useEffect(()=>{
    let mounted=true
    fail(false)
    set(undefined)
    api.folder_contents(index,page,query).then(data=>{
      if(mounted) set(data)
    }).catch(()=>{if(mounted)fail(true)})
    return ()=>{mounted=false}
  },[api,index,page,query])
  function filter(value:string){go(0);search(value)}
  return <dialog ref={dialog} className="member-dialog" onClose={close}
    aria-labelledby="detail-title" onKeyDown={e=>{
      if(e.ctrlKey && e.code==='KeyF'){e.preventDefault();input.current?.select()}
    }}>
    <div className="member-heading">
      <Folder size={19}/><strong id="detail-title"><bdi>{row.source.name}</bdi></strong>
      <span>{row.source.visibility} · {row.count} 条</span>
      <button id="member-close" className="icon" aria-label="关闭清单" onClick={()=>dialog.current?.close()}><X size={18}/></button>
    </div>
    <div className="member-tools">
      <div className="search"><Search size={16}/>
        <input ref={input} id="member-search" placeholder="搜索标题、UP 主、BV 号" value={query} onChange={e=>filter(e.target.value)}/>
        {query && <button aria-label="显示全部内容" onClick={()=>filter('')}><X size={15}/></button>}
      </div>
      <span className="muted">{query?'匹配 '+(result?.total??'…')+' 条':receipt?'核对时的整夹快照':'删除范围 · 整个收藏夹'}</span>
    </div>
    <div className="members" key={page+':'+query}>
      {result?.items.map(m=><div className="member" key={m.id}>
        <Cover src={image(m.id)} time={m.time}/>
        <div>
          <strong className={m.invalid?'invalid-mark':''}><bdi>{m.title}</bdi></strong>
          <div className="meta"><bdi>{m.uploader||'UP 主未知'}</bdi>　{m.label}</div>
        </div>
      </div>)}
      {!result?.items.length && <div className="empty">{failed?'无法读取清单，请先返回核对':result?'没有匹配内容':'读取清单…'}</div>}
    </div>
    <div className="member-pages">
      <span>{receipt?'这是核对时的清单，不代表当前收藏。':'筛选仅供查看，不会缩小删除范围。'}</span>
      <button className="icon" aria-label="上一页" disabled={page===0} onClick={()=>go(page-1)}><ChevronLeft size={18}/></button>
      <span>{result ? (result.pages ? page+1 : 0)+' / '+result.pages : '…'}</span>
      <button className="icon" id="member-next" aria-label="下一页" disabled={!result||page+1>=result.pages} onClick={()=>go(page+1)}><ChevronRight size={18}/></button>
    </div>
  </dialog>
}
