import { useState } from 'react'
import { Bot, ChevronRight, KeyRound, ShieldCheck } from 'lucide-react'
import { api } from './api'
import { changeScope, dateTime, grantList, restriction, scopes, type Access, type Client, type PermissionRequest } from './model'
import { Blank, Confirm, Find, Issue, Modal, useAction } from './Shared'

const details:Record<string,string>={
  history:'读取账号的观看记录',toview:'读取稍后再看列表',favorites:'仅公开收藏，不包含私密收藏',
  favorites_private:'额外读取已确认的私密收藏夹和其中的视频',
  favorite_proposals:'只能对可见收藏提出整理建议，不能批准或写入',
  content:'读取视频字幕、评论等内容',media:'读取封面、提取画面和音视频片段',
  notes:'在本机创建和查询笔记',asr:'使用已注册的语音识别服务'
}
const decisions={pending:'待处理',approved:'已批准',rejected:'已拒绝',expired:'已失效'}
type Reload=()=>Promise<void>

export function ClientMarker({id}:{id:string}){
  return <span>核对标记 <bdi className="m-id">{id.slice(0,10)}</bdi></span>
}

function ClientEditor({client,all,close,refresh}:{client:Client;all:string[];close:()=>void;refresh:Reload}){
  const initial=grantList(client)
  const [selected,choose]=useState(initial)
  const save=useAction()
  const dirty=initial.length!==selected.length||selected.some(v=>!initial.includes(v))
  const conflict=save.error==='SESSION_BUSY'
  async function submit(){
    await api('access.update',{id:client.id,revision:client.revision,grants:selected})
    await refresh()
    close()
  }
  return <Modal title={client.registered?'客户端权限':'核对初始授权'} close={close} busy={save.busy}>
    <h3><bdi>{client.name}</bdi></h3>
    <small><ClientMarker id={client.id}/></small>
    <p>{client.registered?'仅适用于当前账号，保存后原连接也会生效。':'以下是宿主启动清单，登记前不生效。登记后以管理台为准。'}</p>
    <div className="m-scopes">
      {all.map(scope=>{
        const blocked=restriction(client,scope,selected)
        const effective=client.effective.includes(scope)
        return <label className="m-item" key={scope}>
          <span className="m-grow"><strong>{scopes[scope]}</strong>
            {effective&&<small className="m-positive">当前生效</small>}
            <small>{blocked||details[scope]}</small>
            {!effective&&client.registered&&client.grants.includes(scope)&&<small className="m-red">已授权但未生效</small>}
          </span>
          <input type="checkbox" role="switch" aria-label={scopes[scope]} checked={selected.includes(scope)}
            disabled={!!blocked||save.busy} onChange={e=>choose(changeScope(selected,scope,e.target.checked))}/>
        </label>
      })}
    </div>
    <Issue code={save.error}>{conflict?'其他窗口已修改这份授权。请关闭后刷新并重新核对。':undefined}</Issue>
    <div className="m-buttons">
      <button className="m-link m-red" disabled={!selected.length||save.busy} onClick={()=>choose([])}>全部关闭</button>
      <button className="m-primary" disabled={save.busy||conflict||(!dirty&&client.registered&&initial.length===client.grants.length)}
        onClick={()=>save.run(submit)}>
        {save.busy?'保存中…':!client.registered?'登记并保存':!selected.length?'收回全部权限':'保存权限'}
      </button>
    </div>
  </Modal>
}

function RequestRow({request:r,client,refresh}:{request:PermissionRequest;client?:Client;refresh:Reload}){
  const [choice,decide]=useState<boolean>()
  const pending=r.status==='pending'
  const blocked=!client?.registered?'客户端尚未登记':restriction(client,r.scope,client.effective)
  const name=client?.name||'未登记客户端'
  return <div className="m-request">
    <div className="m-line">
      <div className="m-grow"><h3><KeyRound size={18}/>{scopes[r.scope]}</h3></div>
      <span className={pending?'m-status m-attention':'m-status'}>{decisions[r.status]}</span>
    </div>
    <p><strong><bdi>{name}</bdi></strong> · <ClientMarker id={r.client_id}/></p>
    <small>{dateTime(r.created_at)}</small>
    <p>用途：<bdi>{r.reason||'未说明'}</bdi></p>
    <small className="m-number">申请号 <span className="m-id">{r.id}</span></small>
    {pending&&<>
      <p>{blocked||'仅此客户端和当前账号生效，可在「客户端 → 权限」收回。'}</p>
      <div className="m-buttons">
        <button className="m-ghost" onClick={()=>decide(false)}>拒绝</button>
        <button className="m-primary" disabled={!!blocked} onClick={()=>decide(true)}>批准申请</button>
      </div>
    </>}
    {choice!==undefined&&<Confirm title={choice?'批准这项权限？':'拒绝这项申请？'} close={()=>decide(undefined)}
      accept={choice?'确认批准':'确认拒绝'} danger={!choice} submit={async()=>{
        await api('access.decide',{id:r.id,approve:choice})
        await refresh()
      }}>
      <strong><bdi>{name}</bdi> · {scopes[r.scope]}</strong>
      <p><ClientMarker id={r.client_id}/></p>
      <p>{choice?details[r.scope]+'。仅当前账号生效，可在客户端权限中收回。':'拒绝后，仍可在客户端权限中直接授权。'}</p>
    </Confirm>}
  </div>
}

export function Agents({access,refresh,requests,showRequests}:{
  access:Access;refresh:Reload;requests:boolean;showRequests:(show:boolean)=>void
}){
  const [client,edit]=useState<Client>()
  const [query,search]=useState('')
  const asking=access.requests.filter(r=>r.status==='pending')
  const history=access.requests.filter(r=>r.status!=='pending')
  const clients=new Map(access.clients.map(c=>[c.id,c]))
  const visible=[...asking,...history].filter(r=>
    [r.id,r.client_id,clients.get(r.client_id)?.name,r.reason,scopes[r.scope],decisions[r.status],dateTime(r.created_at)]
      .join(' ').toLowerCase().includes(query.toLowerCase().trim()))
  return <>
    <div className="m-tools">
      <div className="m-tabs">
        <button aria-pressed={!requests} onClick={()=>showRequests(false)}>客户端 <span>{access.clients.length}</span></button>
        <button aria-pressed={requests} onClick={()=>showRequests(true)}>授权申请 <span>{asking.length}</span></button>
      </div>
      {requests&&<Find value={query} change={search} hint="客户端、申请号、用途或时间"/>}
    </div>
    <p>登记或授权前，请让目标客户端调用 <code>bili_doctor</code>，确认 <code>mcp_policy.client_marker</code> 与这里的核对标记一致。名称相同也要核对。</p>
    {requests?<>
      <p>已批准的申请只记录当时的决定。当前生效范围以客户端权限为准。</p>
      <section className="m-board">
        {visible.map(r=><RequestRow key={r.id} request={r} client={clients.get(r.client_id)} refresh={refresh}/>)}
        {!visible.length&&<Blank>{query?'没有匹配的申请':'暂无授权申请'}</Blank>}
      </section>
    </>:<>
      <p className="m-info"><ShieldCheck size={18}/>读取收藏默认只含公开夹，私密收藏需单独授权。整理提案仍由你批准。</p>
      <section className="m-board">
        {access.clients.map(c=><button className="m-client m-item" key={c.id} onClick={()=>edit(c)}>
          <span className="m-tile"><Bot size={22}/></span>
          <span className="m-grow">
            <strong><bdi>{c.name}</bdi></strong>
            <small><ClientMarker id={c.id}/></small>
            <small>{c.source==='startup'?'启动清单 · 待登记，尚未生效':'管理台 · '+(c.effective.length?'生效：'+c.effective.map(s=>scopes[s]).join('、'):'无生效权限')}</small>
            {c.restricted.length>0&&<small>宿主禁止：{c.restricted.map(s=>scopes[s]).join('、')}</small>}
          </span>
          <span className="m-next">{c.registered?'权限':'登记'}<ChevronRight size={17}/></span>
        </button>)}
        {!access.clients.length&&<Blank>尚无可登记的客户端</Blank>}
      </section>
      <p>只列出宿主已提供本地身份的客户端。旧客户端继续使用启动清单。</p>
      {client&&<ClientEditor client={client} all={access.scopes} refresh={refresh} close={()=>edit(undefined)}/>}
    </>}
  </>
}
