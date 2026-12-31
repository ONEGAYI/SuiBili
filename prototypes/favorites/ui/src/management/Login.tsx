import { useEffect, useState } from 'react'
import { BadgeCheck, CircleAlert, Download, LoaderCircle, QrCode, RefreshCw, ScanLine, ShieldCheck } from 'lucide-react'
import { Brand } from '../Art'
import { api } from './api'
import { challenge, type LoginState } from './challenge'
import type { Identity } from './model'
import { Confirm, Issue, useAction } from './Shared'

// A local illustration, not a QR placeholder: a login code only appears after an explicit start.
function Bookmark(){
  return <svg className="m-art" viewBox="0 0 310 220" aria-hidden>
    <defs>
      <linearGradient id="folder-face" x1="0" y1="0" x2=".7" y2="1">
        <stop stopColor="#66e3c2"/><stop offset="1" stopColor="#0e9b86"/>
      </linearGradient>
      <linearGradient id="clip" x2=".8" y2="1">
        <stop stopColor="#5582cf"/><stop offset="1" stopColor="#304f8d"/>
      </linearGradient>
    </defs>
    <ellipse cx="152" cy="197" rx="105" ry="10" fill="#188879" opacity=".09"/>
    <path d="M29 136Q5 93 111 68T278 82Q313 136 230 157T29 136Z" stroke="#7fcabf" strokeWidth="1.6" strokeDasharray="4 6" fill="none"/>
    <path d="M61 177 49 67Q48 54 61 54H100L122 72H232Q242 72 241 82L229 181Z" fill="#087e72"/>
    <g transform="rotate(11 171 107)">
      <rect x="115" y="30" width="126" height="90" rx="10" fill="#c3d3ee" stroke="white" strokeWidth="5"/>
      <path d="m117 87 46-27 42 27 36-11v38H117Z" fill="#9fbde1"/>
    </g>
    <g transform="rotate(-8 142 86)">
      <rect x="78" y="38" width="133" height="93" rx="10" fill="url(#clip)" stroke="#fff" strokeWidth="6"/>
      <path d="m135 64 24 15-24 15Z" stroke="white" strokeLinejoin="round" strokeWidth="5" fill="white"/>
    </g>
    <path d="M57 116Q56 104 69 104H226L252 91 242 177Q240 192 225 192H77Q65 192 64 179Z" fill="url(#folder-face)"/>
    <path d="M86 132H147M86 145H121" stroke="white" strokeWidth="6" strokeLinecap="round" opacity=".76"/>
    <circle cx="232" cy="164" r="31" fill="white"/>
    <circle cx="232" cy="164" r="25" fill="#086c5f"/>
    <path d="m220 164 8 8 15-17" stroke="white" fill="none" strokeWidth="5" strokeLinecap="round" strokeLinejoin="round"/>
    <path d="M263 31v20m-10-10h20M37 148v14m-7-7h14" stroke="#f4b451" strokeWidth="4" strokeLinecap="round"/>
  </svg>
}

export function Login({identity,switching,onSwitch,finish}:{
  identity:Identity;switching:boolean;onSwitch:()=>void;finish:()=>void
}){
  const {trusted}=identity
  const [state,setState]=useState<LoginState>()
  const [confirm,setConfirm]=useState(false)
  const [flow]=useState(()=>challenge(api,setState,identity))
  const cancel=useAction()
  const status=state?.status
  const retry=state?.status==='error'&&state.retry
  useEffect(()=>{if(switching)void flow.start(true)},[switching,flow])
  useEffect(()=>{
    if(status==='verified'||status==='untrusted'){finish();return}
    if(status!=='waiting' && status!=='scanned' && !retry)return
    const poll=()=>{if(!document.hidden)void flow.poll()}
    const timer=retry?undefined:window.setInterval(poll,1800)
    document.addEventListener('visibilitychange',poll)
    return ()=>{window.clearInterval(timer);document.removeEventListener('visibilitychange',poll)}
  },[flow,status,retry,finish])

  const idle=!state
  const scanned=status==='scanned'
  const finished=status==='verified'||status==='untrusted'||status==='active'
  const busy=status==='starting'||status==='verified'||status==='checking'||status==='untrusted'
  const title=switching?'切换 B 站账号':trusted?'重新登录':'登录 SuiBili'
  const caption=scanned?'请在哔哩哔哩确认':status==='active'?'核对当前登录账号':
    status==='expired'?'二维码已过期':status==='waiting'?'用哔哩哔哩扫码':title
  const start=()=>{cancel.reset();void flow.start(switching)}
  return <div className="management m-welcome">
    <div className={'m-gate'+(idle?'':' m-active')}>
      <div className="m-intro">
        <Brand/><Bookmark/>
        <div><h2>收藏由你做主</h2><p>浏览收藏、管理 Agent 权限，逐项核对整理提案。</p></div>
      </div>
      <div className="m-login">
        <h1>{caption}</h1>
        {idle?<>
          <p>{trusted?'登录同一账号后，可恢复这个账号的客户端授权。':'用哔哩哔哩验证身份，并信任这个浏览器。若本机已有登录，请使用同一账号。'}</p>
          <button className="m-primary" onClick={start}><QrCode size={20}/>获取登录二维码</button>
          {trusted&&<button className="m-link" onClick={()=>setConfirm(true)}>切换账号</button>}
          <small><ShieldCheck size={16}/>仅在本人的设备上登录</small>
        </>:<>
          {state.status==='waiting'&&<>
            <img src={state.qr} width="204" height="204" alt="B 站登录二维码" className="m-qr"/>
            <p>同一部手机上，先保存或截屏，再打开哔哩哔哩的「扫一扫 → 相册」选图。确认后回到这里。</p>
            <div className="m-line">
              <a className="m-primary" download="SuiBili-登录.png" href={state.qr}><Download size={17}/>保存二维码</a>
              <button className="m-link" onClick={start}><RefreshCw size={16}/>换一张</button>
            </div>
            <small>请勿分享二维码，用后请从相册删除。</small>
          </>}
          {scanned&&<><BadgeCheck className="m-login-mark"/><p>已扫码，确认后将自动进入管理台。</p></>}
          {busy&&<p role="status"><LoaderCircle className="m-spin"/>{status==='starting'?' 正在获取二维码…':' 正在核实登录…'}</p>}
          {state.status==='expired'&&<p><ScanLine size={20}/>{state.account?
            '仍登录原账号 UID '+state.account+'。如需换号，请重新获取二维码。':'请重新获取二维码后再扫码。'}</p>}
          {state.status==='active'&&<>
            <p>扫码请求已结束。此浏览器当前登录的是 UID {state.account}，请核对后进入。</p>
            <button className="m-primary" onClick={finish}>进入管理台</button>
          </>}
          {state.status==='error'&&<Issue code={state.code}>
            {state.code==='ACCESS_DENIED'?'账号不匹配。请使用本机已登录的账号重新验证。':undefined}
          </Issue>}
          {status==='cancelled'&&<p><CircleAlert size={19}/>本次验证已取消。</p>}
          {!busy&&!finished&&!scanned&&status!=='waiting'&&status!=='cancelling'&&<button className="m-primary"
            onClick={()=>retry?flow.poll():start()}>{retry?'继续核实本次登录':'重新获取二维码'}</button>}
          <Issue code={cancel.error}>未收到取消回执，请检查服务连接并再次取消。</Issue>
          {!finished&&<button className="m-ghost" disabled={cancel.busy} onClick={()=>cancel.run(async()=>{
            await flow.cancel();setState(undefined);finish()
          })}>{cancel.busy?'正在取消…':switching?'取消换号':'取消登录'}</button>}
        </>}
      </div>
    </div>
    {confirm&&<SwitchAccount close={()=>setConfirm(false)} onSwitch={onSwitch}/>}
  </div>
}

export function SwitchAccount({close,onSwitch}:{close:()=>void;onSwitch:()=>void}){
  return <Confirm title="切换 B 站账号？" close={close} accept="获取换号二维码" submit={async()=>onSwitch()}>
    请用新账号扫码。成功后将退出原账号，原账号的授权、待办和历史会保留，不会转给新账号。
  </Confirm>
}
