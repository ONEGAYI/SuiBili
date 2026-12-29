import { useId } from 'react'

export function Brand() {
  return <div className="brand flex items-center gap-2.5">
    <svg width="34" height="34" viewBox="0 0 36 36" aria-hidden>
      <defs><linearGradient id="mark" x2="1" y2="1">
        <stop stopColor="#26caa5"/><stop offset="1" stopColor="#007969"/>
      </linearGradient></defs>
      <path d="M4 10Q4 3 11 3H25Q32 3 32 10V32L18 25L4 32Z" fill="url(#mark)"/>
      <path d="M14 10Q13 9 13 11V21Q13 23 15 22L23 17Q25 16 23 15Z" fill="white"/>
    </svg>
    <span>SuiBili</span>
  </div>
}

const palette = [
  ['#3969db','#78a5ff'], ['#019779','#54d8b7'], ['#8653cf','#bb94ff'],
  ['#df8a24','#ffc85d'], ['#7c8b9e','#b7c6d9']
]
export function Folder({n, size = 20}: {n:number, size?:number}) {
  const [deep, light] = palette[n] ?? palette[4]
  const id = useId()
  return <svg width={size} height={size} viewBox="0 0 28 26" aria-hidden>
    <defs><linearGradient id={id} x1="0" x2=".2" y2="1">
      <stop stopColor={light}/><stop offset="1" stopColor={deep}/>
    </linearGradient></defs>
    <path d="M1 6Q1 3 4 3H10L13 6H24Q27 6 27 9V19Q27 23 23 23H5Q1 23 1 19Z" fill={deep}/>
    <rect x="3.5" y="8" width="21" height="9" rx="1" fill="white" opacity=".91"/>
    <path d="M1 12Q1 10 3 10H25Q27 10 27 12V20Q27 23 24 23H4Q1 23 1 20Z" fill={'url(#'+id+')'}/>
  </svg>
}

// Original offline covers: illustrated signal plots, board layouts and chip packages.
const covers = [
  ['#092642','#185c86','#65f6db','FIFO'], ['#132349','#5f57a1','#b3a8ff','UART'],
  ['#0c312e','#117b74','#a5f8c1','PWM'], ['#152d25','#21633d','#e5cd79','PCB'],
  ['#19284a','#3460aa','#64dbff','I²C'], ['#443524','#976134','#ffdb8c','KIT'],
  ['#1a2144','#6b3c80','#ffa794','RTL'], ['#101c3d','#2354a1','#70d6ff','FPGA'],
  ['#3e2131','#a64b42','#ffda92','CLK'], ['#102337','#125f74','#8ce3f7','RST']
]
export function Cover({id, time}: {id:string, time:string}) {
  const k = Number(id.slice(1))-1
  const uid = useId()
  const [bg, shade, neon, name] = covers[k % covers.length]
  const kind = [0,1,2,3,4,2,0,2,1,4][k%10]
  const caption = k < 10 ? name : ['EDA','IC','LAB','BUS','ARM','IO','PCB','DC','SPI','DEV'][k%10]
  return <div className="cover" aria-hidden>
    <svg viewBox="0 0 192 108" width="100%" height="100%">
      <defs>
        <radialGradient id={uid} cx=".72" cy=".34" r=".81">
          <stop stopColor={shade}/><stop offset="1" stopColor={bg}/>
        </radialGradient>
        <pattern id={uid+'g'} width="12" height="12" patternUnits="userSpaceOnUse">
          <path d="M0 12V0H12" fill="none" stroke={neon} opacity=".22"/>
        </pattern>
      </defs>
      <rect width="192" height="108" fill={'url(#'+uid+')'}/>
      <rect width="192" height="108" fill={'url(#'+uid+'g)'}/>
      {kind === 0 && <>
        <text x="12" y="40" fill="white" fontFamily="Consolas" fontWeight="bold" fontSize="35">{caption}</text>
        {[0, 1, 2].map(i=><path key={i} d="M-10 12H9V0H31V12H53V0H75V12H97V0H119V12H141V0H163V12H185V0H215"
          transform={'translate('+(-i*10)+' '+(52+i*19)+')'} stroke={i===1?'#ffcc75':neon} strokeWidth="2.5" fill="none"/>)}
        <path d="M121 0V108M167 0V108" stroke="white" strokeDasharray="4 4" opacity=".6"/>
      </>}
      {kind === 1 && <>
        <g transform="translate(0 2)" stroke={neon} fill="none" strokeWidth="2.5">
          <path d="M56 50L114 26L152 62L86 85L56 50L152 62"/>
          {[[50,50],[114,26],[152,62],[86,85]].map(([x,y],i)=>
            <g key={x}><circle cx={x} cy={y} r={i===0?24:16} fill={bg}/>
              <text x={x} y={y+5} textAnchor="middle" stroke="none" fill="white" fontSize={i===0?21:15} fontWeight="bold">S{i}</text></g>)}
        </g>
      </>}
      {(kind===2 || kind===3) && <g transform={'translate('+(kind===2?82:108)+' 50) rotate('+(kind===2?-25:28)+')'}>
        {[0,90,180,270].map(r=><g key={r} transform={'rotate('+r+')'}>
          {[-26,-17,-8,1,10,19,28].map((x,i)=><g key={x}>
            <path d={'M'+x+' 28v'+(10+i%3*7)+'l14 14v65'} stroke={neon} strokeWidth="1.6" opacity=".7" fill="none"/>
            <path d={'M'+x+' 29v10'} stroke="#ead8b6" strokeWidth="4"/>
            <circle cx={x+14} cy={52+i%3*7} r="3" stroke={neon} fill={bg} strokeWidth="1.6"/>
          </g>)}
        </g>)}
        <rect x="-32" y="-30" width="64" height="64" rx="4" fill="#050f1d"/>
        <rect x="-32" y="-33" width="64" height="62" rx="4" fill="#182c39" stroke="#739e9f" strokeWidth="2"/>
        <circle cx="-24" cy="-24" r="3" fill={neon}/>
        <text x="0" y="5" textAnchor="middle" fill="white" fontFamily="Consolas" fontWeight="bold" fontSize="19">{caption}</text>
      </g>}
      {kind===4 && <>
        <rect x="13" y="10" width="167" height="87" rx="6" fill="#142433" stroke="#94adc8" strokeWidth="4"/>
        <rect x="22" y="18" width="113" height="70" fill={'url(#'+uid+'g)'}/>
        <path d="M21 55Q34 5 48 55T76 55T104 55T132 55" stroke={neon} fill="none" strokeWidth="3"/>
        <path d="M21 64H39V36H65V64H94V36H121V64H132" stroke="#ffc175" fill="none" strokeWidth="2"/>
        {[30,56].map(y=><circle key={y} cx="157" cy={y} r="9" fill="#7792ad" stroke="white" strokeWidth="2"/>)}
      </>}
    </svg>
    <span>{time}</span>
  </div>
}
