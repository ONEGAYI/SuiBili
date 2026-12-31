import { useEffect, useRef, useState } from 'react'
import { ArrowLeft, ChevronRight, Eye, ImageOff, LockKeyhole } from 'lucide-react'
import { Folder } from '../Art'
import { api } from './api'
import { matchVideos, type FolderEntry, type SavedVideo, type Video } from './model'
import { Blank, codeOf, Find, Issue, Modal } from './Shared'

type Page<T>={items:T[];next_cursor?:string|null;partial_error?:string;busy?:boolean}
type Shelf={directory:Page<FolderEntry>;pages:Record<string,Page<Video>>}
const directory='directory',all='all'
const title=(folder:FolderEntry)=>folder.title||'未命名收藏夹'
const privacy=(f:FolderEntry)=>f.visibility==='public'?'公开':f.visibility==='private'?'私密':'公开性未知'

function Cover({video}:{video:Video}){
  const [broken,hide]=useState(false)
  const url=video.cover_url
  const duration=video.duration_sec
  return <span className="m-cover">
    {!broken&&url&&/^https:\/\/i[012]\.hdslb\.com\//.test(url)?
      <img src={url} loading="lazy" alt="" referrerPolicy="no-referrer" crossOrigin="anonymous"
        onError={()=>hide(true)}/>:<ImageOff size={18}/>}
    {duration!=null&&duration>0&&<span>{Math.floor(duration/60)}:{String(duration%60).padStart(2,'0')}</span>}
  </span>
}

export function Library(){
  const [shelf,setShelf]=useState<Shelf>({directory:{items:[]},pages:{}})
  const [target,open]=useState(directory)
  const [folders,findFolder]=useState('')
  const [term,search]=useState('')
  const [invalid,filter]=useState(false)
  const [detail,show]=useState<SavedVideo>()
  const reading=useRef(new Set<string>())
  const {items:entries}=shelf.directory
  const listing=target===directory
  const folder=entries.find(f=>f.media_id===target)
  const page=listing?shelf.directory:shelf.pages[target]
  const loaded=entries.flatMap(f=>shelf.pages[f.media_id]?.items.map(video=>({...video,folder:title(f)}))??[])
  const rows=folder?(page as Page<Video>)?.items.map(v=>({...v,folder:title(folder)}))??[]:loaded
  const videos=matchVideos(rows,term,invalid)
  const groups=entries.filter(f=>[title(f),f.media_id].join(' ').toLowerCase().includes(folders.trim().toLowerCase()))
  const error=page?.partial_error
  const reset=error==='INVALID_CURSOR'

  async function read(id:string,again=false){
    if(reading.current.has(id))return
    reading.current.add(id)
    const isDirectory=id===directory
    const old=again?undefined:isDirectory?shelf.directory:shelf.pages[id]
    const cursor=old?.next_cursor
    function apply(data:Page<FolderEntry|Video>){
      if(isDirectory)setShelf(s=>({...s,directory:data as Page<FolderEntry>}))
      else setShelf(s=>({...s,pages:{...s.pages,[id]:data as Page<Video>}}))
    }
    const items=old?.items??[]
    apply({items,busy:true})
    try{
      const result=await api<Page<FolderEntry|Video>>('library.list',{
        ...(!isDirectory&&{target:id}),...(cursor&&{cursor})
      })
      apply({...result,items:[...items,...result.items]})
    }catch(e){
      apply({items,next_cursor:cursor,partial_error:codeOf(e)})
    }finally{reading.current.delete(id)}
  }
  useEffect(()=>{void read(directory)},[])
  function enter(id:string){
    if(target===id)return
    open(id);search('');filter(false);window.scrollTo(0,0)
    if(id!==directory&&id!==all&&!shelf.pages[id])void read(id)
  }
  return <>
    <div className="m-tools">
      {folder?<button className="m-link" onClick={()=>enter(directory)}><ArrowLeft size={18}/>返回目录</button>:
        <div className="m-tabs">
          <button aria-pressed={listing} onClick={()=>enter(directory)}>收藏夹 <span>{entries.length}</span></button>
          <button aria-pressed={!listing} onClick={()=>enter(all)}>已读视频 <span>{loaded.length}</span></button>
        </div>}
      <Find value={listing?folders:term} change={listing?findFolder:search} hint={listing?'搜索已读目录的名称或夹号':'在已读内容中搜标题、UP 主、BV 号或夹名'}/>
    </div>
    {folder&&<h2><Folder n={1} size={26}/><bdi>{title(folder)}</bdi></h2>}
    <div className="m-line">
      <p><Eye size={16}/> 只读 · {listing?
        '已读 '+entries.length+' 个夹'+(page?.next_cursor||error?'，目录未读完':'，打开后读取视频'):
        (folder?privacy(folder)+' · 已读 '+rows.length+(folder.media_count!=null?' / '+folder.media_count:'')+' 条':
          '仅限已打开的收藏夹，跨夹分别计数')+(page?.next_cursor||error?' · 未读完':'')}</p>
      {!listing&&<label className="m-filter"><input type="checkbox" checked={invalid} onChange={e=>filter(e.target.checked)}/>仅失效候选</label>}
    </div>
    {listing?
      <div className="m-folders">
        {groups.map((f,i)=><button key={f.media_id} onClick={()=>enter(f.media_id)}>
          <Folder n={i%4} size={32}/>
          <span className="m-grow"><strong><bdi>{title(f)}</bdi></strong>
            <small>{f.visibility==='private'&&<LockKeyhole size={13}/>} {privacy(f)} · {f.media_count==null?'数量未知':f.media_count+' 条'}
              {shelf.pages[f.media_id]&&' · 已读 '+shelf.pages[f.media_id].items.length}</small>
            <small className="m-id">#{f.media_id}</small>
          </span><ChevronRight size={17}/>
        </button>)}
      </div>:!!videos.length&&<section className="m-board">
        {videos.map((v,i)=><button key={[v.folder,v.bvid,i].join('-')} className="m-item m-film"
          title="查看视频详情" onClick={()=>show(v)}>
          <Cover video={v}/>
          <span className="m-grow">
            <strong><bdi>{v.title||'无标题视频'}</bdi></strong>
            <small><bdi>{v.uploader||'UP 主未知'}</bdi>{v.bvid&&' · '+v.bvid}</small>
            <small><bdi>{v.folder}</bdi>{v.invalid_candidate&&<span className="m-red"> · 失效候选</span>}</small>
          </span>
        </button>)}
      </section>}
    {!page?.busy&&!error&&!(listing?groups:videos).length&&<Blank>{listing?
      (folders?'已读目录中没有匹配的收藏夹':'暂无收藏夹'):
      target===all&&!loaded.length?'打开收藏夹后，可在这里搜索已读视频。':
      invalid?'已读范围内没有匹配的失效候选':'已读范围内没有匹配的视频'}</Blank>}
    <Issue code={error}/>
    {page?.busy?<Blank loading>正在读取{listing?'目录':'视频'}…</Blank>:
      (error||page?.next_cursor)&&<div className="m-more">
        <button className="m-ghost" onClick={()=>read(target,reset)}>
          {reset?'从头读取':error?'重试':'继续读取'+(listing?'目录':'视频')}
        </button>
      </div>}
    {detail&&<Modal title="视频详情" close={()=>show(undefined)}>
      <div className="m-video-detail">
        {detail.cover_url&&<Cover video={detail}/>}
        <h3><bdi>{detail.title||'无标题视频'}</bdi></h3>
        <p><bdi>{detail.uploader||'UP 主未知'}</bdi> · {detail.bvid||'BV 号未知'}</p>
        <p>收藏夹：<bdi>{detail.folder}</bdi></p>
        {detail.invalid_candidate&&<p className="m-red">平台状态与失效标记一致，仅供核对。</p>}
      </div>
    </Modal>}
  </>
}
