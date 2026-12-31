import { useState } from 'react'
import { ChevronDown, ChevronRight, ClipboardList, RefreshCw, Trash2 } from 'lucide-react'
import { api } from './api'
import { actions, dateTime, describeChange, matchReview, noReadback, outcomes, pendingReview,
  reconciliation, reviewLabel, type Proposal, type ReceiptState } from './model'
import { Blank, Confirm, Find, Issue, useAction } from './Shared'

type Props={refresh:()=>Promise<void>;open:(id:string)=>void}

function Receipt({record:p,refresh}:{record:Proposal;refresh:Props['refresh']}){
  const check=useAction()
  const [report,show]=useState('')
  const mode=reconciliation(p)
  return <div className="m-receipt">
    {p.completed_at&&<p>完成时间：{dateTime(p.completed_at)}</p>}
    {p.status==='running'&&<p role="status">执行中，结果会自动刷新。离开页面不会取消本批。</p>}
    {mode==='available'&&<div className="m-recheck">
      <p>部分结果尚未核实。只回读收藏状态，不会再次发送写入。</p>
      <button className="m-ghost" disabled={check.busy} onClick={()=>check.run(async()=>{
        show('')
        const result=await api<ReceiptState>('review.reconcile',{id:p.id})
        await refresh()
        if(reconciliation(result)==='available')show('仍有结果无法确认。请先查看当前收藏，不要重复提交。')
      })}><RefreshCw size={16}/>{check.busy?'正在核实…':'核实结果'}</button>
      <Issue code={check.error}/>
      {report&&<small role="status">{report}</small>}
    </div>}
    {mode==='unavailable'?<p>{noReadback}</p>:!p.items.length&&<p>这份记录没有可查的逐项明细。</p>}
    {p.items.map((item,i)=>{
      const result=item.result??p.results[i]
      const suggestion=item.original
      return <div className="m-step" key={i}>
        <div className="m-line">
          <strong>{i+1}. <bdi>{item.title||item.bvid||item.source_name||'收藏夹 #'+item.source}</bdi></strong>
          <span className={'m-status'+(result==='applied'?' m-positive':result==='uncertain'||result==='copied'?' m-attention':'')}>
            {mode==='unavailable'&&result==='uncertain'?'结果未知':outcomes[result]||'暂无结果'}
          </span>
        </div>
        {item.bvid&&item.title&&<small className="m-id">{item.bvid}</small>}
        {suggestion&&<p>原建议：<bdi>{describeChange(suggestion)}</bdi></p>}
        <p>{result==='applied'||result==='copied'?'已执行':'核对方案'}：<bdi>{describeChange(item,result)}</bdi></p>
        {(suggestion?.reason||item.reason)&&<small>理由：<bdi>{suggestion?.reason||item.reason}</bdi></small>}
      </div>
    })}
  </div>
}

export function RecordRow({record:p,open,refresh}:{record:Proposal}&Props){
  const [expanded,expand]=useState(false)
  const pending=p.status==='pending'
  const mode=reconciliation(p)
  const names=[...new Set(p.items.map(row=>actions[row.action]))]
  const heading=names.length?names.slice(0,3).join('、')+(names.length>3?'等':'')+' · '+p.items.length+' 项':
    mode==='unavailable'?'旧版回执':'收藏整理'
  const first=p.items[0]
  const snippet=first?.title||first?.reason||first?.bvid||first?.source_name
  return <div className="m-record">
    <button className="m-item" aria-expanded={pending?undefined:expanded}
      onClick={()=>pending?open(p.id):expand(!expanded)}>
      <span className="m-tile"><ClipboardList size={21}/></span>
      <span className="m-grow">
        <strong>{heading}</strong>
        {snippet&&<span className="m-snippet"><bdi>{snippet}</bdi></span>}
        {mode==='unavailable'&&!p.client&&!p.created_at?<small>缺少执行记录，无法核实</small>:
          <small><bdi>{p.client||'未记录来源'}</bdi> · {dateTime(p.created_at)}</small>}
      </span>
      <span className="m-next">
        <span className={'m-status'+(mode==='available'?' m-attention':pending||p.status==='applied'?' m-positive':'')}>
          {reviewLabel(p)}
        </span>
        {expanded?<ChevronDown size={17}/>:<ChevronRight size={17}/>}
      </span>
    </button>
    <small className="m-number">提案号 <span className="m-id">{p.id}</span></small>
    {expanded&&<Receipt record={p} refresh={refresh}/>}
  </div>
}

export function Records({records,history,showHistory,open,refresh}:{
  records:Proposal[];history:boolean;showHistory:(history:boolean)=>void
}&Props){
  const [query,search]=useState('')
  const [clear,ask]=useState(false)
  const awaiting=records.filter(pendingReview).length
  const visible=records.filter(p=>pendingReview(p)!==history&&matchReview(p,query))
  return <>
    <div className="m-tools">
      <div className="m-tabs">
        <button aria-pressed={!history} onClick={()=>showHistory(false)}>待办 <span>{awaiting}</span></button>
        <button aria-pressed={history} onClick={()=>showHistory(true)}>执行历史 <span>{records.length-awaiting}</span></button>
      </div>
      <Find value={query} change={search} hint="提案号、来源、时间或内容"/>
    </div>
    {history&&<div className="m-line">
      <p>保留 30 天。可核实的仍在待办。</p>
      <button className="m-link m-red" disabled={records.length===awaiting} onClick={()=>ask(true)}>
        <Trash2 size={16}/>清除历史
      </button>
    </div>}
    <section className="m-board">
      {visible.map(p=><RecordRow key={p.id} record={p} open={open} refresh={refresh}/>)}
      {!visible.length&&<Blank>{query?'没有匹配的记录':history?'暂无执行历史':'暂无需要处理的提案'}</Blank>}
    </section>
    {clear&&<Confirm title="清除全部已处理历史？" danger accept="清除全部历史" close={()=>ask(false)}
      submit={async()=>{await api('review.clear');await refresh()}}>
      将清除这个账号的全部执行历史，包括无法核实的旧版回执，不受当前筛选影响。待办不会清除，也不会撤销收藏操作。
    </Confirm>}
  </>
}
