import type { FolderAction, FolderReader } from './FolderActions'
import type { ReceiptState } from './management/model'

export const labels={
  move:'移动',copy:'复制',add:'加入',remove:'移除',cleanup:'清理失效',
  rename_folder:'重命名收藏夹',delete_folder:'删除收藏夹',
}
export type Folder={name:string;visibility:string;id:string}
export type Target={title:string;visibility?:string;id:string}
export type Method='move'|'copy'
export type VideoRow={
  bvid:string;title:string;uploader:string;time?:string;action:Method|'add'|'remove'|'cleanup'
  source:Folder|null;target:Folder|null;reason:string;invalid:number|null
  original?:{action:VideoRow['action'];source?:string|null;target?:string|null}
}
export type Row=(VideoRow|FolderAction)&{stale?:string}
export type State=ReceiptState&{
  code?:string;error?:string;canReject?:boolean;id?:string;rows?:Row[];selected?:number[];edit?:number
  enabled?:boolean;interactive?:boolean;canReload?:boolean;targets?:Target[];review_id?:string
}
export type ReviewOp='open'|'decision'|'status'|'reconcile'|'revise'
export function reviewReply(kind:ReviewOp,res:State):State|undefined{
  if(res.status!=='pending')return res
  // A status lookup is only a receipt. Reopen the original for a fresh editable snapshot.
  if(kind==='status')return {status:'awaiting_review',id:res.id,canReload:true}
  // Dismissing native confirmation without a replacement snapshot keeps the current draft.
  return res.rows?res:undefined
}

export interface Bridge extends FolderReader {
  proposal():Promise<State>
  decline():Promise<State>
  save_selection(ids:number[],serial:number):Promise<boolean>
  revise?(indices:number[],action:Method|null,target:string|null):Promise<State>
  execute?(indices:number[],confirmedDeletions?:number[]):Promise<State>
  status?():Promise<State>
  reconcile?():Promise<State>
}

export const tabKey=(row:Row)=>'bvid' in row && row.target?row.action+'-'+row.target.id:row.action
export const dangerous=(row:Row)=>['delete_folder','remove','cleanup'].includes(row.action)
export const editable=(row:Row)=>!row.stale && ['add','move','copy'].includes(row.action)

export function destination(target:Target){
  return target.title+'（'+(target.visibility?target.visibility+' · ':'')+target.id+'）'
}

export function suggested(row:Row,targets:Target[]){
  if(!('bvid' in row) || !row.original)return null
  const {action,target}=row.original
  if(action===row.action && (target??null)===(row.target?.id??null))return null
  const before=targets.find(t=>t.id===target)
  return labels[action]+(target?'到 '+(before?destination(before):'收藏夹 '+target):'')
}

export function revisionPreview(videos:VideoRow[],options:Target[],action:Method|null,value:string){
  // Folder IDs can exceed Number.MAX_SAFE_INTEGER. The option, preview and request share one ID.
  const next=options.find(t=>t.id===value)
  const target=next?.id??null
  const changed=videos.filter(v=>(action && action!==v.action) || (target && target!==v.target?.id)).length
  return {target,changed,next}
}

// Keep every index anchored to the original plan, even when grouping by an edited destination.
export function byDestination(rows:Row[]){
  const groups=new Map<string,number[]>()
  rows.forEach((row,i)=>{
    const key=tabKey(row)
    if(!groups.has(key))groups.set(key,[])
    groups.get(key)!.push(i)
  })
  return groups
}

export function restored(rows:Row[],selected:number[]=[]){
  return new Set(selected.filter(i=>rows[i] && !rows[i].stale).map(String))
}

export function editOptions(rows:Row[],ids:number[],targets:Target[]){
  const indices=ids.filter(i=>editable(rows[i]))
  const videos=indices.map(i=>rows[i] as VideoRow)
  const bvs=new Set(videos.map(row=>row.bvid))
  const edited=new Set(indices)
  const blocked=new Set(videos.map(row=>row.source?.id))
  rows.forEach((row,i)=>{
    if(row.action==='delete_folder')blocked.add(row.source.id)
    if(!edited.has(i) && 'bvid' in row && bvs.has(row.bvid)){
      if(row.target)blocked.add(row.target.id)
      if(row.source && row.action!=='copy')blocked.add(row.source.id)
    }
  })
  const methods:Method[]=videos.length && videos.every(row=>row.action!=='add')?['move','copy']:[]
  return {indices,methods,targets:videos.length && bvs.size===videos.length?targets.filter(t=>!blocked.has(t.id)):[]}
}

export function impact(rows:Row[],picked:Set<string>){
  const indices=rows.flatMap((row,i)=>picked.has(String(i)) && !row.stale?[i]:[])
  const leaving=new Map<string,number>()
  let removals=0
  for(const i of indices){
    const row=rows[i]
    if(row.action==='remove'||row.action==='cleanup')removals++
    if(row.source && ['move','remove','cleanup'].includes(row.action)){
      leaving.set(row.source.id,(leaving.get(row.source.id)??0)+1)
    }
  }
  const deletions=indices.flatMap(index=>{
    const row=rows[index]
    if(row.action!=='delete_folder')return []
    const removed=leaving.get(row.source.id)??0
    const remaining=row.count===null || removed>row.count?null:row.count-removed
    return [{index,row,remaining,removed}]
  })
  return {indices,deletions,removals}
}

// Every accepted save advances the revision. A rejected/stale save invalidates this queue.
export function saveInOrder(save:Bridge['save_selection'],serial=0){
  let previous=Promise.resolve(true)
  return (indices:number[])=>{
    previous=previous.then(ok=>ok && save(indices,++serial)).catch(()=>false)
    return previous
  }
}

type Request=<T>(action:string,data?:object)=>Promise<T>
export function webBridge(id:string,api:Request):Bridge{
  let review_id=''
  const send=<T>(action:string,data:object={})=>api<T>('review.'+action,{review_id,...data})
  function bind(state:State){
    if(state.status==='pending'||state.status==='running'){
      if(!state.review_id || state.review_id===review_id)throw new Error('INVALID_SNAPSHOT')
      review_id=state.review_id
    }
    return state
  }
  return {
    proposal:async()=>bind(await api<State>('review.open',{id})),
    save_selection:async(indices,serial)=>{
      const saved=await send<{ok:boolean;review_id?:string}>('select',{indices,serial})
      if(!saved.ok || !saved.review_id || review_id===saved.review_id)return false
      review_id=saved.review_id
      return true
    },
    revise:async(indices,action,target)=>bind(await send<State>('revise',{
      indices,...(action?{action}:{}),...(target!==null?{target}:{}),
    })),
    folder_contents:(index,page,query)=>send('contents',{index,page,query}),
    covers:async ids=>(await send<{images:Record<string,string|null>}>('covers',{ids})).images,
    execute:(indices,confirmed_deletions)=>send('execute',{indices,confirmed_deletions}),
    decline:()=>send('decline'),
    status:()=>send('status'),
    reconcile:()=>api('review.reconcile',{id}),
  }
}
