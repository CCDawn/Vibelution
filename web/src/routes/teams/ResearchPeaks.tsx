import { useId } from "react";
import styles from "./ResearchPeaks.module.css";

// A small vector masthead. All shapes are local and noninteractive.
function Pine({x,y,h,c}:{x:number,y:number,h:number,c:string}){
 return <g transform={`translate(${x} ${y}) scale(${h/60})`} fill={c}>
 <path d="M-1 0v-10l-13 2 8-12-6 2 7-12-5 2 7-13-4 2L0-60 7-39 3-41 10-28 5-30 12-18 6-20 14-8 1-10V0Z"/>
 </g>
}
export default function Peaks(){
 const id = useId();
 return <svg aria-hidden="true" className={styles.peaks} viewBox="0 0 1030 164" preserveAspectRatio="xMidYMid slice">
 <defs>
  <linearGradient id={id + "air"} x1="0" y1="0" x2="0" y2="1"><stop stopColor="#cee5ff"/><stop offset=".8" stopColor="#f3faff"/></linearGradient>
  <linearGradient id={id + "rock"} x2=".25" y2="1"><stop stopColor="#689bde"/><stop offset="1" stopColor="#cfebff"/></linearGradient>
  <linearGradient id={id + "frost"} x1="0" x2="1"><stop stopColor="#f1f6ff"/><stop offset=".26" stopColor="#f1f6ff" stopOpacity=".68"/><stop offset=".56" stopColor="#f1f6ff" stopOpacity="0"/></linearGradient>
 </defs>
 <path fill={"url(#" + id + "air)"} d="M0 0h1030v164H0z"/>
 <circle cx="669" cy="58" r="36" fill="#fff" opacity=".8"/>
 <path fill="#fff" opacity=".52" d="M386 65q21-4 40-4t43-4q31 0 48 4h28l50 4z M713 42q35-3 63-8 43-1 54 3l48 5z"/>
 <path d="M90 142 233 100 295 110 359 88 420 103 479 62 512 90 576 70 654 102 705 78 751 90 820 43 897 78 956 36 1000 61 1030 55V164H90Z" fill="#c2ddf8"/>
 <path d="M221 155 318 116 422 89 470 100 531 71 554 65 600 20 621 44 631 46 647 65 661 69 697 100 733 122 856 154Z" fill={"url(#" + id + "rock)"}/>
 <path d="M340 127 422 89 467 100 526 72 552 64 600 20 574 68 590 62 570 88 539 95 499 123 506 111 481 121 403 139Z" fill="#f5fbff"/>
 <path d="M600 20 621 44 631 46 646 65 661 69 697 100 660 84 650 88 622 60 618 64 611 51 604 55Z" fill="#f9fcff"/>
 <path d="m600 20 2 32 17 44-24-22-13 9 14-29-17 9Z" fill="#aacdf2"/>
 <path d="m602 21 15 28 7 3 14 22-17-14 3 11-13-20-4-16Z" fill="#86b0e5"/>
 <path d="M595 120 690 86 738 50 779 77 816 83 876 40 973 99 1030 75V164H510Z" fill={"url(#" + id + "rock)"}/>
 <path d="M615 119 685 88 738 50 724 74 742 66 712 101 720 84 686 108 652 111ZM738 51l43 26 34 7 61-44-12 24 8-4-22 27-19 4-8 8-44-9-15-14-10 3Z" fill="#f7fbff"/>
 <path fill="#8eb9ed" d="M307 129Q419 98 482 111T600 128Q682 131 797 96T1030 86V164H211Z"/>
 <path fill="#e9f5ff" d="M175 164Q342 96 476 121C583 134 629 160 822 108Q962 76 1030 98V164Z"/>
 {Array.from({length:67},(_,i)=>{let x=376+i*10;return <Pine key={i} x={x} y={144+9*Math.sin(i/9)} h={12+(i*7)%21} c="#8fb9ea"/>})}
 <path fill="#bedcff" d="M275 164Q434 118 552 143T770 132T1030 112V164Z"/>
 {[[482,152,44],[493,154,35],[514,160,26],[731,152,37],[755,157,62],[769,158,49],[783,151,36],[904,157,50],[924,152,68],[938,158,40],[951,157,50],[969,150,76],[995,160,60],[1014,167,98],[1027,158,65]].map(([x,y,h])=><Pine key={x} x={x} y={y} h={h} c="#568bd0"/>)}
 <path fill="#eef8ff" d="M290 164Q434 124 557 152T854 140T1030 133V164Z"/>
 <path fill="#98beef" d="M710 164Q873 131 911 143T1030 134V164Z"/>
 {[[810,177,59],[824,174,39],[859,174,54],[878,177,72],[962,170,53],[978,166,46],[1005,180,98],[1027,181,80]].map(([x,y,h])=><Pine key={x} x={x} y={y} h={h} c="#386fb9"/>)}
 <path fill={"url(#" + id + "frost)"} d="M0 0H1030V164H0Z"/>
 {Array.from({length:48},(_,i)=><circle key={i} cx={320+(i*107)%708} cy={(i*i*7+31)%143} r={.75+i%3*.36} fill="#fff" opacity=".82"/>)}
 </svg>
}
