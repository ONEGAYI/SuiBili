import { useCallback, useEffect, useState } from 'react'
import {
  ArrowUpRight, Bot, ChevronRight, CircleUserRound, ClipboardCheck, FolderHeart, House,
  KeyRound, RefreshCw, Settings, ShieldCheck
} from 'lucide-react'
import { WebApproval } from '../Approval'
import { Brand } from '../Art'
import { Account } from './Account'
import { Agents, ClientMarker } from './Agents'
import { Library } from './Library'
import { Login } from './Login'
import { Preferences } from './Preferences'
import { RecordRow, Records } from './Records'
import { Blank, Issue, usePolling, useRead } from './Shared'
import { dateTime, pendingReview, scopes, type Identity, type Access, type Proposal } from './model'
import './management.css'

const sections={
  home:['首页',House],library:['我的收藏',FolderHeart],reviews:['审批中心',ClipboardCheck],
  agents:['Agent 管理',Bot],account:['账号管理',CircleUserRound],settings:['设置',Settings]
} as const
type Section=keyof typeof sections
type Page=Section|'history'|'requests'
type Navigate=(page:Page)=>void
type Read<T>=ReturnType<typeof useRead<T>>
type Desk={items:Proposal[]}

export function Management(){
  const auth=useRead<Identity>('auth.status')
  const {data:identity,error,refresh}=auth
  const [switching,switchAccount]=useState(false)
  const [checking,lock]=useState(false)
  const finish=useCallback(async()=>{
    lock(true)
    await refresh()
    switchAccount(false);lock(false)
  },[refresh])
  const active=identity?.trusted&&identity.logged_in
  usePolling(auth,active&&!switching?20000:0)
  useEffect(()=>{
    if(!active||switching){document.title='登录 · SuiBili';return}
    const check=()=>{if(!document.hidden)void refresh()}
    window.addEventListener('suibili-session-expired',finish)
    window.addEventListener('pageshow',check)
    return ()=>{
      window.removeEventListener('suibili-session-expired',finish)
      window.removeEventListener('pageshow',check)
    }
  },[active,switching,refresh,finish])
  if(error||!identity||checking)return <div className="management m-welcome">
    <div className="m-check"><Brand/>
      {error?<Issue code={error} retry={refresh}/>:<Blank loading>正在验证浏览器…</Blank>}
    </div>
  </div>
  if(switching||!active)return <Login key={String(switching)} switching={switching}
    onSwitch={()=>switchAccount(true)} identity={identity} finish={finish}/>
  return <Console key={identity.session_id} identity={identity} refresh={refresh} switchAccount={()=>switchAccount(true)}/>
}

function Console({identity,refresh,switchAccount}:{
  identity:Identity;refresh:()=>Promise<void>;switchAccount:()=>void
}){
  const [page,setPage]=useState<Page>('home')
  const section:Section=page==='requests'?'agents':page==='history'?'reviews':page
  const [proposal,inspect]=useState<string>()
  const desk=useRead<Desk>('review.list')
  const access=useRead<Access>('access.list')
  const records=desk.data?.items??[]
  const running=records.some(r=>r.status==='running')
  const todo=records.filter(pendingReview)
  const requests=access.data?.requests.filter(r=>r.status==='pending')??[]
  const {refresh:refreshDesk}=desk
  usePolling(desk,!proposal&&(section==='home'||section==='reviews')?(running?3500:20000):0)
  usePolling(access,!proposal&&(section==='home'||section==='agents')?20000:0)
  const nav=(target:Section,count?:number)=>{
    const [label,Icon]=sections[target]
    return <button aria-label={label} aria-current={section===target?'page':undefined}
      onClick={()=>go(target)}><Icon size={20}/><span>{label}</span>{!!count&&<small>{count}</small>}</button>
  }
  function go(next:Page){
    if(page===next)return
    window.history.pushState({page:next},'')
    setPage(next)
  }
  function open(id:string){
    window.history.pushState({page},'')
    inspect(id)
  }
  useEffect(()=>{
    const back=(e:PopStateEvent)=>{
      if(proposal)void refreshDesk()
      inspect(undefined)
      const p=e.state?.page
      setPage(Object.hasOwn(sections,p)||p==='requests'||p==='history'?p:'home')
    }
    window.addEventListener('popstate',back)
    return ()=>window.removeEventListener('popstate',back)
  },[proposal,refreshDesk])
  useEffect(()=>{
    window.scrollTo(0,0)
    document.title=proposal?'核对收藏 · SuiBili':sections[section][0]+' · SuiBili'
  },[section,proposal])
  if(proposal)return <WebApproval key={proposal} id={proposal} onBack={()=>window.history.back()}/>
  const busy=(section==='reviews'&&desk.busy)||(section==='agents'&&access.busy)||(section==='home'&&(access.busy||desk.busy))
  function reload(){
    if(section==='home'||section==='reviews')void refreshDesk()
    if(section==='home'||section==='agents')void access.refresh()
    if(section==='account')void refresh()
  }
  return <div className="management m-shell">
    <div className="m-bar">
      <Brand/>
      <nav aria-label="主要导航" className="m-nav">
        {nav('home')}{nav('library')}{nav('reviews',todo.length)}{nav('agents',requests.length)}
      </nav>
      <nav aria-label="个人导航" className="m-personal">{nav('account')}{nav('settings')}</nav>
      <div className="m-local"><ShieldCheck size={18}/>本机管理台</div>
    </div>
    <main className="m-page">
      <div className="m-heading">
        <h1>{sections[section][0]}</h1>
        {section==='home'&&<span className="m-live"><i/>本机服务在线</span>}
        {section!=='library'&&section!=='settings'&&<button className="m-icon" disabled={busy}
          aria-label="刷新" title="刷新" onClick={reload}><RefreshCw size={18} className={busy?'m-spin':''}/></button>}
      </div>
      {section==='home'&&<>
        <button className="m-identity" onClick={()=>go('account')}><CircleUserRound size={18}/>
          B 站 UID {identity.account_id}<ChevronRight size={15}/>
        </button>
        <Home desk={desk} access={access} todo={todo} requests={requests} open={open} go={go}/>
      </>}
      {section==='library'&&<Library/>}
      {section==='reviews'&&<>
        <Issue code={desk.error} retry={desk.refresh}/>
        {desk.data?<Records records={records} open={open} refresh={desk.refresh} history={page==='history'}
          showHistory={show=>go(show?'history':'reviews')}/>:!desk.error&&<Blank loading>正在读取提案…</Blank>}
      </>}
      {section==='agents'&&<>
        <Issue code={access.error} retry={access.refresh}/>
        {access.data?<Agents access={access.data} refresh={access.refresh} requests={page==='requests'}
          showRequests={show=>go(show?'requests':'agents')}/>:!access.error&&<Blank loading>正在读取客户端…</Blank>}
      </>}
      {section==='account'&&<Account identity={identity} refresh={refresh} switchAccount={switchAccount}/>}
      {section==='settings'&&<Preferences/>}
    </main>
  </div>
}

function Home({desk,access,todo,requests,open,go}:{
  desk:Read<Desk>;access:Read<Access>;todo:Proposal[];requests:Access['requests'];open:(id:string)=>void;go:Navigate
}){
  return <>
    <div className="m-totals">
      <button onClick={()=>go('reviews')}>
        <span><ClipboardCheck size={20}/>审批待办</span><strong>{desk.data?todo.length:'—'}</strong><ArrowUpRight size={19}/>
      </button>
      <button onClick={()=>go('requests')}>
        <span><KeyRound size={20}/>授权申请</span><strong>{access.data?requests.length:'—'}</strong><ArrowUpRight size={19}/>
      </button>
    </div>
    <div className="m-overview">
      <section className="m-board">
        <div className="m-section m-line"><h2>收藏提案</h2>
          <button className="m-link" onClick={()=>go(todo.length?'reviews':'history')}>{todo.length?'查看全部':'执行历史'}<ChevronRight size={16}/></button>
        </div>
        <Issue code={desk.error} retry={desk.refresh}/>
        {todo.slice(0,4).map(p=><RecordRow key={p.id} record={p} open={open} refresh={desk.refresh}/>)}
        {!todo.length&&!desk.error&&<Blank loading={!desk.data}>{desk.data?'暂无需要处理的提案':'正在读取提案…'}</Blank>}
      </section>
      <section className="m-board">
        <div className="m-section m-line"><h2>待授权</h2>
          <button className="m-link" onClick={()=>go(requests.length?'requests':'agents')}>{requests.length?'查看全部':'管理客户端'}<ChevronRight size={16}/></button>
        </div>
        <Issue code={access.error} retry={access.refresh}/>
        {requests.slice(0,4).map(r=><button key={r.id} className="m-item" onClick={()=>go('requests')}>
          <span className="m-tile"><Bot size={20}/></span>
          <span className="m-grow">
            <strong>{scopes[r.scope]}</strong>
            <small><bdi>{access.data?.clients.find(c=>c.id===r.client_id)?.name}</bdi> · <ClientMarker id={r.client_id}/></small>
            <small>{dateTime(r.created_at)}</small>
          </span><ChevronRight size={17}/>
        </button>)}
        {!requests.length&&!access.error&&<Blank loading={!access.data}>{access.data?'暂无待处理申请':'正在读取申请…'}</Blank>}
      </section>
    </div>
  </>
}
