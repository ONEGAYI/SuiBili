import { useState } from 'react'
import { ArrowLeftRight, CircleUserRound, LogOut, MonitorCheck, ShieldOff } from 'lucide-react'
import { api } from './api'
import { SwitchAccount } from './Login'
import { dateTime, type Device, type Identity } from './model'
import { Confirm } from './Shared'

export function Account({identity,refresh,switchAccount}:{
  identity:Identity;refresh:()=>Promise<void>;switchAccount:()=>void
}){
  const [dialog,ask]=useState<'switch'|'logout'|'clear'|Device>()
  const close=()=>ask(undefined)
  const devices=identity.devices??[]
  const clear=dialog==='clear'
  return <>
    <section className="m-board">
      <div className="m-person">
        <span className="m-tile"><CircleUserRound size={27}/></span>
        <div className="m-grow"><h2>UID {identity.account_id}</h2><p>当前 B 站账号</p></div>
        <button className="m-ghost" onClick={()=>ask('switch')}><ArrowLeftRight size={16}/>切换账号</button>
      </div>
      <div className="m-section"><h2>受信任的浏览器 <small>{devices.length}</small></h2>
        <p>撤销后，该浏览器需要重新扫码，不影响其他浏览器或 Agent 权限。</p></div>
      {devices.map(d=><div className="m-item" key={d.id}>
        <MonitorCheck size={19}/>
        <div className="m-grow"><strong>{d.current?'当前浏览器':'其他浏览器'}</strong>
          <p>{dateTime(d.created_at)} 绑定</p><small className="m-id">{d.id}</small>
        </div>
        <button className="m-link m-red" onClick={()=>ask(d)}>撤销信任</button>
      </div>)}
    </section>
    <section className="m-board">
      <div className="m-item">
        <LogOut size={19}/>
        <div className="m-grow"><strong>退出登录</strong><p>停止本机的账号访问，保留授权。同号复登可恢复。</p></div>
        <button className="m-ghost" onClick={()=>ask('logout')}>退出</button>
      </div>
      <div className="m-item">
        <ShieldOff size={19}/>
        <div className="m-grow"><strong>退出并清除授权</strong>
          <p>清除本账号已登记客户端的授权、待处理申请和浏览器信任。旧式客户端的启动授权不受影响。</p></div>
        <button className="m-ghost m-red" onClick={()=>ask('clear')}>退出并清权</button>
      </div>
    </section>
    {dialog==='switch'?<SwitchAccount close={close} onSwitch={switchAccount}/>:dialog==='logout'||clear?
      <Confirm title={clear?'退出并清除管理台授权？':'退出当前账号？'} danger={clear} close={close}
        submit={async()=>{await api('auth.logout',{clear});await refresh()}} accept={clear?'退出并清除授权':'确认退出'}>
        UID {identity.account_id} 将在本机退出。
        {clear?<>
          <p>本账号已登记的客户端需重新授权，待处理申请和浏览器信任将清除。之后可用其他 B 站账号重新扫码登录。</p>
          <p><strong>旧式客户端仍保留启动授权。</strong>请在宿主中修改 <code>--access</code> 或环境变量 <code>SUIBILI_MCP_ACCESS</code>，并重启对应的 MCP 服务。</p>
        </>:'各客户端授权将保留，同号重新登录后恢复。'}
      </Confirm>:dialog&&<Confirm title="撤销浏览器信任？" danger close={close}
        submit={async()=>{await api('auth.revoke',{id:dialog.id});await refresh()}} accept="确认撤销">
        {dialog.current?'当前浏览器会立即离开管理台。':'该浏览器将不能再打开管理台。'}
        <p>绑定于 {dateTime(dialog.created_at)}</p><span className="m-id">{dialog.id}</span>
      </Confirm>}
  </>
}
