import { createRoot } from 'react-dom/client'
import { useEffect, useRef, useState } from 'react'
import { Inbox, X } from 'lucide-react'
import { Brand } from './Art'
import { Editor } from './Editor'
import { Review } from './Review'
import { Library } from './Library'
import { Approval } from './Approval'
import { initial, type Active, type Apply, type Edit, type Snapshot } from './model'
import './style.css'
import { Management } from './management/Management'

function Session({data,apply}:{data:Active; apply:Apply}) {
  const [history,setHistory] = useState<Edit[][]>(()=>[data.plan.changes.map(initial)])
  const [scope,navigate] = useState(()=>data.plan.changes.every(op=>op.action==='remove')?'risk':'all')
  if (data.receipt || data.plan.status!=='pending') {
    return <Review key={data.plan.status} data={data} apply={apply}/>
  }
  return <Editor data={data} apply={apply} scope={scope} navigate={navigate}
    rows={history.at(-1)!} replace={rows=>setHistory(h=>[...h.slice(-49),rows])}
    undo={history.length>1?()=>setHistory(h=>h.slice(0,-1)):undefined}/>
}

function App() {
  const [data,setData] = useState<Snapshot>()
  const [message,notify] = useState('')
  const [busy,setBusy] = useState(false)
  const lock = useRef(false)
  const apply:Apply = async operation=>{
    if (lock.current) return
    lock.current = true
    setBusy(true)
    notify('')
    try {
      setData(await operation())
    } catch(error) {
      notify(error instanceof Error ? error.message : '暂时无法读取本地演练库')
      const fresh = await window.pywebview.api.snapshot().catch(()=>null)
      if (fresh) setData(fresh)
    } finally {
      lock.current = false
      setBusy(false)
    }
  }

  useEffect(()=>{
    const load = ()=>apply(window.pywebview.api.snapshot)
    if (typeof window.pywebview?.api?.snapshot === 'function') load()
    else window.addEventListener('pywebviewready',load,{once:true})
    return ()=>window.removeEventListener('pywebviewready',load)
  },[])

  useEffect(()=>{
    if (!data || (data.plan && data.plan.status!=='pending')) return
    const poll = setInterval(()=>{
      if (!data.plan || data.plan.deadline*1000<=Date.now()) apply(window.pywebview.api.snapshot)
    },1000)
    return ()=>clearInterval(poll)
  },[data])

  return <>
    <main inert={busy && !!data?.plan}>
      {data?.plan ? <Session key={data.plan.id} data={{...data,plan:data.plan}} apply={apply}/> :
        <div className="empty idle">
          <Brand/><Inbox size={38}/>
          <h1>{data?'暂无待审提案':'正在打开审批台'}</h1>
          {data && <span>收到演练提案后会在这里显示。你也可以稍后再来。</span>}
        </div>}
    </main>
    {message && <div role="alert">{message}<button aria-label="关闭提示" onClick={()=>notify('')}><X size={16}/></button></div>}
  </>
}

const root = createRoot(document.getElementById('root')!)
function start() {
  const api=window.pywebview.api
  root.render('favorites' in api ? <Library/> : 'proposal' in api ? <Approval/> : <App/>)
}
if (document.documentElement.dataset.suibili==='web') root.render(<Management/>)
else if (window.pywebview?.api && Object.keys(window.pywebview.api).length) start()
else window.addEventListener('pywebviewready',start,{once:true})
