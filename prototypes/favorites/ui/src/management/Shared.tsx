import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { CircleAlert, Inbox, LoaderCircle, Search, X } from 'lucide-react'
import { api } from './api'

const errors:Record<string,string>={
  INVALID_CURSOR:'已读位置已失效，请从头读取。',
  LOGIN_REQUIRED:'当前账号已退出，请重新登录。',
  SESSION_EXPIRED:'登录已失效，请重新验证。',
  ACCESS_DENIED:'当前身份或宿主限制不允许这项操作。',
  LOGIN_FAILED:'B 站未能核实账号，请检查网络后重新扫码。',
  SESSION_BUSY:'状态已更新或仍在执行，请刷新后重试。',
  STORE_UNAVAILABLE:'本机凭据库不可用，请检查凭据后端和解锁状态。',
  STORE_ERROR:'无法读取或保存本机数据，请检查凭据库和目录权限。',
  INVALID_REQUEST:'内容无效或记录已变更，请刷新后核对。',
  RATE_LIMITED:'B 站暂时限流，请稍后再试。',NETWORK_TIMEOUT:'读取超时，请稍后再试。',
  NETWORK_ERROR:'无法连接服务，请检查本机管理台是否仍在运行。',
  BAD_RESPONSE:'响应不完整，请重新读取。',
  asr_config_invalid:'语音识别配置无效，请检查已注册的服务。',
  asr_config_syntax:'请先修复 config.toml 中的语音识别配置。'
}
export const codeOf=(e:unknown)=>e instanceof Error?e.message:'NETWORK_ERROR'
export const message=(code:string)=>Object.hasOwn(errors,code)?errors[code]:'暂时无法完成操作，请检查服务状态。'

export function useRead<T>(action:string){
  const [data,setData]=useState<T>()
  const [error,setError]=useState('')
  const [busy,wait]=useState(false)
  const sequence=useRef(0)
  const refresh=useCallback(async()=>{
    const ticket=++sequence.current
    wait(true)
    try{
      const value=await api<T>(action)
      if(sequence.current===ticket){setData(value);setError('')}
    }catch(e){if(sequence.current===ticket)setError(codeOf(e))}
    finally{if(sequence.current===ticket)wait(false)}
  },[action])
  useEffect(()=>{void refresh();return ()=>{sequence.current++}},[refresh])
  return {data,error,busy,refresh}
}

// Schedule the next poll only after the current read has settled. A slow response
// must not be perpetually superseded by the next timer tick.
export function usePolling(read:{busy:boolean;refresh:()=>Promise<void>},interval:number){
  const {busy,refresh}=read
  useEffect(()=>{
    if(!interval||busy)return
    let done=false,pending=false
    async function check(){
      if(document.hidden||pending)return
      pending=true
      window.clearTimeout(timer)
      await refresh()
      pending=false
      if(!done)timer=window.setTimeout(check,interval)
    }
    let timer=window.setTimeout(check,interval)
    document.addEventListener('visibilitychange',check)
    return ()=>{done=true;window.clearTimeout(timer);document.removeEventListener('visibilitychange',check)}
  },[busy,refresh,interval])
}

export function useAction(){
  const [busy,wait]=useState(false)
  const [error,fail]=useState('')
  const lock=useRef(false)
  async function run(action:()=>Promise<void>){
    if(lock.current)return
    lock.current=true
    wait(true);fail('')
    try{await action()}catch(e){fail(codeOf(e))}
    finally{wait(false);lock.current=false}
  }
  return {run,busy,error,reset:()=>fail('')}
}

export function Issue({code,retry,children}:{code?:string;retry?:()=>void;children?:ReactNode}){
  if(!code)return null
  return <div className="m-issue" role="alert"><CircleAlert size={18}/>
    <div>{children??message(code)}</div>
    {retry&&<button className="m-link" onClick={retry}>重新读取</button>}
  </div>
}

export function Blank({children,loading=false}:{children:ReactNode;loading?:boolean}){
  return <div className="m-blank" role="status">{loading?<LoaderCircle className="m-spin"/>:<Inbox/>}{children}</div>
}

export function Find({value,change,hint}:{value:string;change:(v:string)=>void;hint:string}){
  return <label className="m-find"><Search size={17}/>
    <input value={value} placeholder={hint} aria-label={hint} onChange={e=>change(e.currentTarget.value)}
      onKeyDown={e=>{if(e.key==='Escape')change('')}}/>
    {value&&<button aria-label="清空搜索" onClick={()=>change('')}><X size={17}/></button>}
  </label>
}

export function Modal({title,close,busy,children}:{title:string;close:()=>void;busy?:boolean;children:ReactNode}){
  const ref=useRef<HTMLDialogElement>(null)
  const id=useId()
  useEffect(()=>{
    const dialog=ref.current!
    dialog.showModal()
    return ()=>dialog.close()
  },[])
  return <dialog ref={ref} aria-labelledby={id} onCancel={e=>{e.preventDefault();if(!busy)close()}}>
    <div className="m-line"><h2 id={id}>{title}</h2>
      <button aria-label="关闭" className="m-icon" disabled={busy} onClick={close}><X size={20}/></button>
    </div>{children}
  </dialog>
}

export function Confirm({title,accept,close,submit,danger,children}:{
  title:string;accept:string;close:()=>void;submit:()=>Promise<void>;danger?:boolean;children:ReactNode
}){
  const action=useAction()
  return <Modal title={title} close={close} busy={action.busy}>
    <div className="m-confirm">{children}</div>
    <Issue code={action.error}/>
    <div className="m-buttons">
      <button className="m-ghost" disabled={action.busy} onClick={close}>取消</button>
      <button className={danger?'m-destructive':'m-primary'} disabled={action.busy}
        onClick={()=>action.run(async()=>{await submit();close()})}>{action.busy?'处理中…':accept}</button>
    </div>
  </Modal>
}
