export type Device={id:string;current:boolean;created_at:number}
export type Identity={trusted:boolean;logged_in:boolean;account_id?:string;session_id?:string;devices?:Device[]}

export type Client={
  id:string;name:string;registered:boolean;source:'startup'|'management'
  grants:string[];effective:string[];restricted:string[];revision?:string
}
export type PermissionRequest={
  id:string;client_id:string;scope:string;reason:string;created_at:number
  status:'pending'|'approved'|'rejected'|'expired'
}
export type Access={clients:Client[];requests:PermissionRequest[];scopes:string[]}

export const scopes:Record<string,string>={
  history:'观看历史',toview:'稍后再看',favorites:'读取公开收藏',favorites_private:'读取私密收藏',
  content:'内容阅读',media:'媒体处理',notes:'本地笔记',asr:'语音识别',favorite_proposals:'提交收藏提案'
}

const dependsOnFavorites=(scope:string)=>scope==='favorites_private'||scope==='favorite_proposals'

export function restriction(client:Client,scope:string,selected:string[]){
  if(client.restricted.includes(scope))return '宿主已禁止，需在宿主解除限制'
  if(dependsOnFavorites(scope) && !selected.includes('favorites'))return '需先开启「读取公开收藏」'
  return ''
}

export function grantList(client:Client){
  const allowed=client.grants.filter(s=>!client.restricted.includes(s))
  return allowed.filter(s=>!restriction(client,s,allowed))
}

export function changeScope(grants:string[],scope:string,checked:boolean){
  if(checked)return [...grants,scope]
  return grants.filter(s=>s!==scope && !(scope==='favorites' && dependsOnFavorites(s)))
}

export type Change={
  action:string;source?:string|null;target?:string|null;source_name?:string;target_name?:string
  bvid?:string;title?:string;new_title?:string;reason?:string;result?:string;original?:Change
}
export type ReceiptState={
  status:string;results?:string[];items?:Change[];reconciliation?:'available'|'unavailable'
}
export type Proposal=ReceiptState&{
  id:string;client?:string;created_at:number;completed_at?:number
  items:Change[];results:string[]
}

export const actions:Record<string,string>={
  move:'移动',copy:'复制',add:'添加',remove:'移除收藏',cleanup:'清理失效',rename_folder:'重命名收藏夹',delete_folder:'删除收藏夹'
}
export const statuses:Record<string,string>={
  pending:'待审批',running:'执行中',applied:'已执行',partial:'部分执行',uncertain:'待核实',
  rejected:'已拒绝',expired:'已过期',stale:'已过时',failed:'执行失败'
}
export const outcomes:Record<string,string>={
  applied:'已核实',copied:'仅完成复制',stale:'已过时',not_sent:'未发送',skipped:'未选中',uncertain:'待核实',failed:'未成功'
}

export function reconciliation(p:ReceiptState){
  if(p.status==='pending'||p.status==='running')return
  if(p.reconciliation)return p.reconciliation
  // Older list responses carry only status and display rows.
  if(p.status==='uncertain'||p.results?.includes('uncertain')||p.items?.some(i=>i.result==='uncertain')){
    return p.items?.length===0?'unavailable':'available'
  }
}

export const noReadback='旧版未保存核实所需的执行记录，无法判断当时是否生效。请查看当前收藏，不要重复提交。'

export function needsCheck(p:ReceiptState){
  return reconciliation(p)==='available'
}

export function reviewLabel(p:Proposal){
  const mode=reconciliation(p)
  if(mode)return mode==='available'?'待核实':'结果未知'
  return statuses[p.status]||'状态未知'
}

export function pendingReview(p:Proposal){
  return p.status==='pending'||p.status==='running'||needsCheck(p)
}

export function describeChange(row:Change,result?:string){
  const folder=(id:string,name?:string)=>name?name+'（#'+id+'）':'#'+id
  const route=[
    row.source?folder(row.source,row.source_name):'',
    row.target?folder(row.target,row.target_name):row.new_title
  ].filter(Boolean).join(' → ')
  return (result==='copied'?'复制':actions[row.action]||row.action)+(route?' · '+route:'')
}

export const dateTime=(seconds:number)=>seconds?new Date(seconds*1000).toLocaleString('zh-CN',{
  year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false
}):'时间未知'

export function matchReview(p:Proposal,query:string){
  const term=query.trim().toLowerCase()
  if(!term)return true
  const includes=(...values:(string|undefined)[])=>values.join(' ').toLowerCase().includes(term)
  return includes(p.id,p.client,dateTime(p.created_at),p.completed_at?dateTime(p.completed_at):'',reviewLabel(p),
    reconciliation(p)==='unavailable'?'旧版回执':'') ||
    p.items.some(row=>includes(row.bvid,row.title,row.reason,describeChange(row),row.original && describeChange(row.original)))
}

export type FolderEntry={media_id:string;title:string;visibility:'public'|'private'|null;media_count:number|null}
export type Video={
  bvid:string|null;title:string;uploader:string;invalid_candidate:boolean;duration_sec?:number|null;cover_url?:string|null
}
export type SavedVideo=Video&{folder:string}
export function matchVideos(rows:SavedVideo[],query:string,invalidOnly:boolean){
  const term=query.toLowerCase().trim()
  return rows.filter(row=>(!invalidOnly||row.invalid_candidate) &&
    (!term || [row.title,row.uploader,row.bvid,row.folder].join(' ').toLowerCase().includes(term)))
}

export type Settings={
  version:string;session_store:string;mode:'auto'|'desktop'|'web';port:number;active_port?:number
  asr:{enabled:boolean;default:string;providers:string[];trigger:'when_no_subtitles'|'always'}
  media:{count:number};revision:string
}
export function settingsPayload({mode,port,asr,media,revision}:Settings){
  return {mode,port,revision,asr:{enabled:asr.enabled,default:asr.default,trigger:asr.trigger},media:{count:media.count}}
}
