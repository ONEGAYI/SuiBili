import * as Menu from '@radix-ui/react-dropdown-menu'
import { useEffect, useRef, useState } from 'react'
import { ArrowRight, Check, ChevronDown, CircleMinus, Copy, Ellipsis, FolderInput, Inbox, ListChecks,
  Keyboard, MoveRight, RotateCcw, Search, SkipForward, Sparkles, Undo2, X } from 'lucide-react'
import { Cover, Folder } from './Art'
import { Clock, Rail, SelectionBar, Summary, Tick } from './Shared'
import { counts, initial, labels, type Active, type Apply, type Edit } from './model'
import { change } from './selection'
import { usePicker } from './usePicker'

interface Props {
  data: Active
  apply: Apply
  rows: Edit[]
  replace: (rows: Edit[])=>void
  undo: (()=>void) | undefined
  scope: string
  navigate: (name:string)=>void
}

function Popup({button, children, align='end'}:{
  button: React.ReactElement; children: React.ReactNode; align?:'start'|'end'
}) {
  return <Menu.Root modal={false}>
    <Menu.Trigger asChild>{button}</Menu.Trigger>
    <Menu.Portal><Menu.Content className="menu" align={align} sideOffset={6} collisionPadding={12}>
      {children}
    </Menu.Content></Menu.Portal>
  </Menu.Root>
}

export function Editor({data,apply,rows,replace,undo,scope,navigate}:Props) {
  const {folders, videos, plan} = data
  const originals = new Map(plan.changes.map(op=>[op.video,op]))
  const [picked,setPicked] = useState(new Set<string>())
  const [query,setQuery] = useState('')
  const search = useRef<HTMLInputElement>(null)
  const risk = scope === 'risk'
  const skipped = scope === 'skipped'
  const regular = rows.filter(op=>op.action!=='remove')
  const toFile = regular.filter(op=>op.enabled)
  const removed = rows.filter(op=>op.action==='remove')
  const ignored = regular.filter(op=>!op.enabled)
  const destinations = (name:string) => toFile.filter(op=>op.target===name)
  const group = risk ? removed : skipped ? ignored : scope === 'all' ? toFile : destinations(scope)
  const matches = group.filter(op => [op.video,...videos[op.video]].join(' ').toLowerCase()
    .includes(query.trim().toLowerCase()))
  const visible = matches.map(item=>item.video)
  const selected = visible.filter(id=>picked.has(id))
  const n = selected.length
  const picker = usePicker(visible, picked, setPicked)
  const included = rows.filter(op=>op.enabled)
  const removals = counts(included).remove
  const title = risk ? '移除建议' : skipped ? '已跳过' : scope === 'all' ? '整理清单' : scope
  const api = window.pywebview.api

  function open(name:string) {
    navigate(name)
    setPicked(new Set())
    setQuery('')
    picker.list.current?.scrollTo(0,0)
  }

  function modify(ids:string[], edit:(item:Edit)=>Edit) {
    const next = rows.map(item=>ids.includes(item.video) ? edit(item) : item)
    if (next.some((op,i)=>op.action!==rows[i].action || op.enabled!==rows[i].enabled || op.target!==rows[i].target)) {
      replace(next)
    }
    setPicked(change(picked, ids,'clear'))
  }
  const restore = (ids:string[])=>modify(ids, op=>initial(originals.get(op.video)!))
  const skip = (ids:string[])=>modify(ids, op=>({...op,enabled:!op.enabled}))
  const mode = (ids:string[], action:'move'|'copy')=>modify(ids, op=>({...op,action}))
  const reroute = (ids:string[], target:string)=>modify(ids, op=>({...op,target}))

  function goBack() {
    if (undo) {
      undo()
      setPicked(new Set())
    }
  }
  useEffect(()=>{
    function key(e:KeyboardEvent) {
      if (document.querySelector('[role=menu]')) return
      if (picker.dragging.current) {
        if (e.key==='Escape') picker.end(true)
        return
      }
      const ctrl = e.ctrlKey || e.metaKey
      if (ctrl && e.code==='KeyF') {
        e.preventDefault()
        search.current?.select()
      }
      if (e.target instanceof HTMLInputElement) {
        if (e.key==='Escape') { setQuery(''); search.current?.blur() }
        return
      }
      if (ctrl && e.code==='KeyZ') { e.preventDefault(); goBack() }
    }
    window.addEventListener('keydown',key)
    return ()=>window.removeEventListener('keydown',key)
  })

  function entry(id:string, key:string, icon:React.ReactNode, label:string, count:string|number) {
    return <button id={id} key={id} className={'nav-item '+(key==='risk'?'risk':'')}
      aria-current={scope===key?'page':undefined} onClick={()=>open(key)}>
      {icon}<span>{label}</span><small>{count}</small>
    </button>
  }

  function targets(ids:string[], current?:string|null) {
    return folders.map((folder,i)=><Menu.Item id={'to-'+i} key={folder} onSelect={()=>reroute(ids,folder)}>
      <Folder n={i} size={17}/>{folder}{folder===current && <Check className="ml-auto"/>}
    </Menu.Item>)
  }

  function line(op:Edit) {
    const id = op.video
    const [name,author,time] = videos[id]
    const orig = originals.get(id)!
    const changed = op.target!==orig.target || op.action!==orig.action
    const active = picked.has(id)
    return <div key={id} data-video={id} className={'video '+(active?'picked':'')}>
      <div className="marquee-origin"/>
      <Tick id={'pick-'+id} on={active} label={'选择：'+name}
          click={e=>{ if(e.detail===0) picker.toggle(id,e.shiftKey) }}/>
      <Cover id={id} time={time}/>
      <div className="description min-w-0">
        <div className="title truncate" title={name}>{name}</div>
        <div className="meta flex items-center gap-2">
          <span className="truncate">{author}</span><i/>
          <Popup align="start" button={<button className="reason"><Sparkles/>理由</button>}>
            <Menu.Label className="explain">
              <strong>原建议 · {labels[orig.action]}{orig.target && '到'+orig.target}</strong>
              <span>{orig.reason}</span>
            </Menu.Label>
          </Popup>
        </div>
      </div>
      <div className="marquee-origin filler"/>
      {risk ? <span className={'target '+(op.enabled?'danger':'')}>{op.enabled?'将移除':'保留原收藏'}</span> : <>
        <span className={'action '+op.action} title={op.action==='copy'?'在默认收藏夹保留原件':'离开默认收藏夹'}>
          {labels[op.action]}到
        </span>
        <span className="target"><Folder n={folders.indexOf(op.target!)} size={17}/>{op.target}
          {changed && <b title="已修改 AI 建议">•</b>}
        </span>
        <Popup button={<button className="icon more" aria-label={'调整：'+name}><Ellipsis size={19}/></button>}>
          {!skipped && <>
            <Menu.Label>调整去向</Menu.Label>{targets([id],op.target)}<Menu.Separator/>
            <Menu.Item onSelect={()=>mode([id],op.action==='copy'?'move':'copy')}>
              {op.action==='copy'?<MoveRight/>:<Copy/>}{op.action==='copy'?'改为移动':'改为复制'}
            </Menu.Item>
          </>}
          <Menu.Item onSelect={()=>skip([id])}>{skipped?<Undo2/>:<SkipForward/>}{skipped?'重新纳入':'跳过这条'}</Menu.Item>
          {changed && <Menu.Item onSelect={()=>restore([id])}><RotateCcw/>恢复原建议</Menu.Item>}
        </Popup>
      </>}
    </div>
  }

  return <>
    <Rail data={data} items={included} tips={
      <Popup align="start" button={<button id="tips" className="icon" title="选择与快捷键" aria-label="选择与快捷键"><Keyboard size={19}/></button>}>
        <Menu.Label className="tips">
          <strong>批量编辑</strong>
          <span>从方框拖选，再往回拖可缩小范围。从已选项起拖则连续取消。在行间空白处拖动可框选。</span>
          <dl>
            <dt>连续选择</dt><dd>Shift + 单击</dd>
            <dt>切换单项</dt><dd>Ctrl + 单击</dd>
            <dt>全选当前结果</dt><dd>Ctrl + A</dd>
            <dt>取消选择</dt><dd>Esc</dd>
            <dt>撤销上一步</dt><dd>Ctrl + Z</dd>
          </dl>
          <span>勾选仅用于批量编辑。「移除建议」默认保留，选好后点「纳入移除」，核对时整批确认。</span>
        </Menu.Label>
      </Popup>
    }>
      {entry('inbox','all',<ListChecks/>,'整理清单',toFile.length)}
      {entry('skipped','skipped',<SkipForward/>,'已跳过',ignored.length)}
      <h3>按去向</h3>
      {folders.map((folder,i)=>entry('folder-'+i,folder,<Folder n={i}/>,folder,destinations(folder).length))}
      {removed.length>0 && <>
        <div className="divider"/>
        {entry('risk','risk',<CircleMinus/>,'移除建议',removals+' / '+removed.length)}
      </>}
    </Rail>
    <section className="workspace">
      <header>
        <h1>{title} <small>{query ? matches.length+' / ':''}{group.length}</small></h1>
        <div className="search">
          <Search size={16}/>
          <input ref={search} id="search" value={query} placeholder="搜索标题、UP 主" aria-label="搜索当前列表"
            onChange={e=>{setQuery(e.target.value);picker.list.current?.scrollTo(0,0)}}/>
          {query ? <button id="clear-search" onClick={()=>setQuery('')} aria-label="清空搜索"><X size={16}/></button> :
            <kbd>Ctrl F</kbd>}
        </div>
        <Clock deadline={plan.deadline}/>
      </header>
      <SelectionBar ids={visible} picked={picked} update={setPicked}>
        {risk ? <>
          <button id="keep" disabled={!n} onClick={()=>modify(selected,item=>({...item,enabled:false}))}>保留</button>
          <button id="include-removal" className={n?'danger':''} disabled={!n}
            onClick={()=>modify(selected,item=>({...item,enabled:true}))}><CircleMinus/>纳入移除</button>
        </> : <>
          {!skipped && <>
            <Popup button={<button id="destination" disabled={!n}><FolderInput/>改去向<ChevronDown/></button>}>
              <Menu.Label>将选中的 {n} 项改到</Menu.Label>{targets(selected)}
            </Popup>
            <Popup button={<button id="mode" disabled={!n} title="在移动和复制间切换">改方式<ChevronDown/></button>}>
              <Menu.Item id="as-move" onSelect={()=>mode(selected,'move')}><MoveRight/>移动</Menu.Item>
              <Menu.Item id="as-copy" onSelect={()=>mode(selected,'copy')}><Copy/>复制 · 保留原件</Menu.Item>
            </Popup>
          </>}
          <button id="skip" disabled={!n} onClick={()=>skip(selected)}>
            {skipped?<Undo2/>:<SkipForward/>}{skipped?'重新纳入':'跳过'}
          </button>
          <button id="restore" disabled={!n} onClick={()=>restore(selected)} title="恢复选中视频的原始去向与方式">
            <RotateCcw/>恢复建议
          </button>
        </>}
      </SelectionBar>
      <div className="rows" ref={picker.list} tabIndex={-1} {...picker.events}>
        {matches.map(line)}
        {!matches.length && <div className="empty">
          <Inbox size={32}/><strong>{query?'没有匹配的视频':skipped?'还没有跳过的视频':'这里没有待整理的视频'}</strong>
          {query ? <button onClick={()=>setQuery('')}>清空搜索</button> :
            scope!=='all' && <button onClick={()=>open('all')}>查看整理清单</button>}
        </div>}
        {picker.rect && <div className="marquee" style={picker.rect}/>}
      </div>
      <footer>
        <Summary items={included}/>
        <button id="undo-edit" disabled={!undo} className="icon" title="撤销上一步 (Ctrl+Z)" aria-label="撤销上一步" onClick={goBack}><Undo2 size={17}/></button>
        <div className="flex-1"/>
        <button className="quiet" id="reject" onClick={()=>apply(api.reject)}>拒绝全部</button>
        <button className="primary" id="review" disabled={!included.length}
          onClick={()=>apply(()=>api.prepare(included.map(({video,action,target})=>({video,action,target}))))}>
          核对全部 {included.length} 项<ArrowRight size={17}/>
        </button>
      </footer>
    </section>
  </>
}
