import { useState } from 'react'
import { AudioLines, Check, Image, MonitorCog, SlidersHorizontal } from 'lucide-react'
import { api } from './api'
import { settingsPayload, type Settings } from './model'
import { Blank, Issue, useAction, useRead } from './Shared'

const stores:Record<string,string>={
  windows_dpapi:'Windows DPAPI',encrypted_file:'本机密钥加密文件',secret_service:'Secret Service'
}

export function Preferences(){
  const read=useRead<Settings>('settings.get')
  if(read.error)return <Issue code={read.error} retry={read.refresh}/>
  if(!read.data)return <Blank loading>正在读取配置…</Blank>
  return <Form key={read.data.revision} initial={read.data} reload={read.refresh}/>
}

function Form({initial,reload}:{initial:Settings;reload:()=>Promise<void>}){
  const [saved,setSaved]=useState(initial)
  const [draft,update]=useState(initial)
  const [previous,remember]=useState<Settings>()
  const action=useAction()
  const {asr,port,mode,media}=draft
  const registered=asr.providers.includes(asr.default)
  const unchanged=JSON.stringify(settingsPayload(saved))===JSON.stringify(settingsPayload(draft))
  const valid=!asr.enabled||registered
  const conflict=action.error==='SESSION_BUSY'
  const setASR=(values:Partial<Settings['asr']>)=>update({...draft,asr:{...asr,...values}})
  return <form className="m-preferences" onSubmit={e=>{
    e.preventDefault()
    if(!valid||unchanged||conflict)return
    void action.run(async()=>{
      const next=await api<Settings>('settings.update',settingsPayload(draft))
      remember(saved);setSaved(next);update(next)
    })
  }}>
    <fieldset disabled={action.busy}>
      <section className="m-board">
        <h2 className="m-section"><SlidersHorizontal size={19}/>常规</h2>
        <label className="m-item">
          <span className="m-grow">审批入口</span>
          <select value={mode} onChange={e=>update({...draft,mode:e.target.value as Settings['mode']})}>
            <option value="auto">自动选择</option><option value="desktop">桌面</option><option value="web">Web 管理台</option>
          </select>
        </label>
        <p className="m-note">下次交接提案时使用新入口。自动模式优先选择可用的 Windows 桌面，否则使用 Web。</p>
        <label className="m-item">
          <span className="m-grow">管理台端口</span>
          <input type="number" required min={1024} max={65535} value={port||''} onChange={e=>update({...draft,port:Number(e.target.value)})}/>
        </label>
        <p className="m-note">新端口在服务重启后生效。保存后，在本机依次运行：<br/>
          <code className="m-id">suibili desk web-stop</code><br/>
          <code className="m-id">suibili desk web</code><br/>
          打开新地址，重新扫码验证浏览器。</p>
      </section>
      <section className="m-board">
        <h2 className="m-section"><Image size={19}/>媒体处理</h2>
        <label className="m-item">
          <span className="m-grow">默认智能选帧数<small>每次 1–12 帧</small></span>
          <input type="number" required min={1} max={12} value={media.count||''}
            onChange={e=>update({...draft,media:{count:Number(e.target.value)}})}/>
        </label>
      </section>
      <section className="m-board">
        <h2 className="m-section"><AudioLines size={19}/>语音识别</h2>
        <label className="m-item">
          <span className="m-grow">允许转写音频</span>
          <input type="checkbox" role="switch" disabled={!asr.providers.length&&!asr.enabled}
            checked={asr.enabled} onChange={e=>setASR({enabled:e.target.checked})}/>
        </label>
        <label className="m-item">
          <span className="m-grow">默认服务</span>
          <select disabled={!asr.providers.length} value={registered?asr.default:''} onChange={e=>setASR({default:e.target.value})}>
            <option value="">{asr.providers.length?'请选择服务':'尚未注册服务'}</option>
            {asr.providers.map(name=><option key={name} value={name}>{name}</option>)}
          </select>
        </label>
        <label className="m-item">
          <span className="m-grow">直接转写条件</span>
          <select value={asr.trigger} onChange={e=>setASR({trigger:e.target.value as Settings['asr']['trigger']})}>
            <option value="when_no_subtitles">仅确认无字幕时</option><option value="always">不检查字幕</option>
          </select>
        </label>
        <p className="m-note">
          {!valid&&<strong className="m-red">启用前请选择已注册服务。 </strong>}
          只把音频交给选定的服务，失败不切换。请在 config.toml 注册可信服务，并核实服务本身的联网范围。
        </p>
      </section>
      <p>选帧和转写偏好对后续请求生效。可用 <code>suibili doctor</code> 核对默认选帧数和转写配置。</p>
      <Issue code={action.error}>{conflict?'配置已被修改，本次未覆盖。请重新读取后再编辑。':undefined}</Issue>
      <div className="m-save">
        {conflict?<button type="button" className="m-ghost" onClick={()=>action.run(reload)}>放弃修改并重读</button>:
          !unchanged?<button type="button" className="m-link" onClick={()=>{action.reset();update(saved)}}>放弃修改</button>:
          previous&&<>
            <span role="status"><Check size={17}/>已保存</span>
            <button type="button" className="m-link" onClick={()=>update({...previous,revision:saved.revision})}>填回上次值</button>
          </>}
        <button type="submit" className="m-primary" disabled={unchanged||!valid||conflict}>{action.busy?'保存中…':'保存设置'}</button>
      </div>
    </fieldset>
    <section className="m-board m-diagnostic">
      <h2 className="m-section"><MonitorCog size={19}/>运行诊断</h2>
      <dl>
        <dt>服务版本</dt><dd>SuiBili {saved.version}</dd>
        <dt>当前地址</dt><dd>{window.location.hostname}:{saved.active_port??window.location.port}</dd>
        <dt>凭据存储</dt><dd>{stores[saved.session_store]??saved.session_store}</dd>
        <dt>配置来源</dt><dd>config.toml 与程序默认值</dd>
        <dt>默认选帧</dt><dd>{saved.media.count} 帧</dd>
        <dt>语音识别</dt><dd>{saved.asr.enabled?saved.asr.default:'已关闭'}</dd>
      </dl>
    </section>
  </form>
}
