import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
const DIR = process.argv[2] ? path.resolve(process.argv[2]) : path.join(path.dirname(fileURLToPath(import.meta.url)), '图册输出');
const OUT=path.join(DIR,'SVG');fs.mkdirSync(OUT,{recursive:true});
const E=s=>String(s??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const C={ink:'#182c42',blue:'#155d91',muted:'#52677b',pale:'#edf4f9',grid:'#d2dfe9',amber:'#a45a06',warn:'#fff4e3',green:'#267451',purple:'#73518a'};
const drawings=[],wires=[];
function record(module,wire,from,to,purpose,voltage='待核对',status='原图记录'){wires.push({module,wire,from,to,purpose,voltage,status});}
function wrap(s,max=30){const lines=[];for(const p of String(s).split('\n')){let l='',n=0;for(const ch of p){let k=ch.charCodeAt(0)>255?1:0.56;if(n+k>max){lines.push(l);l='';n=0;}l+=ch;n+=k;}lines.push(l);}return lines;}
class Sheet{
 constructor(id,title,subtitle){this.id=id;this.title=title;this.subtitle=subtitle;this.a=[];this.rect(0,0,1600,1100,'#fff','none');this.rect(22,22,1556,1056,'none',C.ink,1.4);this.rect(23,23,1554,102,C.ink,'none');this.text(48,62,'AHU / 模块化电气原理图',19,'#c6dfef');this.text(48,103,title,29,'#fff',700);this.text(1548,65,id,30,'#fff',700,'end');this.text(1548,103,'模块化图册',16,'#c6dfef',400,'end');this.text(48,159,subtitle,17,C.muted);this.line(48,180,1552,180,C.grid,1);this.line(23,1025,1577,1025,C.ink,1.2);this.text(48,1051,'橙色虚线表示需核对的接口',15,C.amber);this.text(48,1073,'线号与端子号分开标注；实心圆表示连接；普通交叉无连接；图示颜色仅供阅读，不规定导线颜色。',14,C.muted);this.text(1548,1053,'SVG 纯矢量 · A3 横向可打印',15,C.muted,400,'end');this.text(1548,1074,id,14,C.muted,600,'end');}
 text(x,y,t,size=18,color=C.ink,weight=400,anchor='start'){if(t==='')return;this.a.push(`<text x="${x}" y="${y}" font-size="${size}" fill="${color}" font-weight="${weight}" text-anchor="${anchor}">${E(t)}</text>`);}
 lines(x,y,t,max=30,size=17,color=C.ink,lh=25){wrap(t,max).forEach((l,i)=>this.text(x,y+i*lh,l,size,color));}
 rect(x,y,w,h,fill='none',stroke=C.grid,sw=1.5,dash=''){this.a.push(`<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${fill}" stroke="${stroke}" stroke-width="${sw}"${dash?` stroke-dasharray="${dash}"`:''}/>`);}
 line(x1,y1,x2,y2,color=C.ink,width=2.2,dash=''){this.a.push(`<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${color}" stroke-width="${width}"${dash?` stroke-dasharray="${dash}"`:''}/>`);}
 circle(x,y,r=4,fill=C.ink,stroke=C.ink){this.a.push(`<circle cx="${x}" cy="${y}" r="${r}" fill="${fill}" stroke="${stroke}" stroke-width="2"/>`);}
 panel(x,y,w,h,title){this.rect(x,y,w,h,'#fff',C.grid);this.rect(x,y,w,40,C.pale,'none');this.text(x+16,y+27,title,19,C.blue,700);}
 note(x,y,w,title,body){const ls=wrap(body,(w-32)/17);const h=64+ls.length*24;this.rect(x,y,w,h,C.warn,'#e2bd84');this.text(x+16,y+29,title,18,C.amber,700);ls.forEach((l,i)=>this.text(x+16,y+59+i*24,l,16,C.amber));return h;}
 box(x,y,w,h,title,sub='',warn=false){this.rect(x,y,w,h,warn?C.warn:C.pale,warn?C.amber:C.ink,1.8,warn?'7 5':'');this.text(x+w/2,y+29,title,20,warn?C.amber:C.ink,700,'middle');if(sub)this.lines(x+14,y+53,sub,(w-28)/16,16,warn?C.amber:C.muted,23);}
 terminal(x,y,label){this.circle(x,y,6,'#fff');this.text(x,y-15,label,15,C.blue,600,'middle');}
 wire(x1,y1,x2,y2,label='',purpose='',warn=false){this.a.push(`<g class="wire" data-wire="${E(label)}"><title>${E(label+' '+purpose)}</title>`);this.line(x1,y1,x2,y2,warn?C.amber:C.ink,2.2,warn?'8 5':'');if(label){if(y1===y2){this.text((x1+x2)/2,y1-13,label,18,warn?C.amber:C.blue,700,'middle');if(purpose)this.text((x1+x2)/2,y1+25,purpose,14,C.muted,400,'middle');}else{this.text(x1+14,(y1+y2)/2+5,label,16,warn?C.amber:C.blue,600);if(purpose)this.text(x1+14,(y1+y2)/2+25,purpose,13,C.muted);}}else if(purpose&&y1===y2)this.text((x1+x2)/2,y1+25,purpose,14,C.muted,400,'middle');this.a.push('</g>');}
 switchV(x,y,tag='',nc=false,warn=false){const color=warn?C.amber:C.ink;this.line(x,y-28,x,y-9,color);this.circle(x,y-9,3,'#fff',color);this.circle(x,y+22,3,'#fff',color);this.line(x,y-9,x+20,y+17,color);this.line(x,y+22,x,y+38,color);if(nc)this.line(x+12,y+10,x,y+22,color);if(tag)this.text(x+37,y+7,tag,19,color,700);}
 contactH(x,y,tag,nc=false){this.line(x-34,y,x-10,y);this.line(x+10,y,x+34,y);this.line(x-10,y-15,x-10,y+15);this.line(x+10,y-15,x+10,y+15);if(nc)this.line(x-17,y+20,x+17,y-20);this.text(x,y-29,tag,18,C.ink,700,'middle');}
 coil(x,y,tag){this.rect(x-45,y-24,90,48,'#fff',C.ink,2);this.text(x,y+7,tag,21,C.ink,700,'middle');this.text(x-50,y+46,'A1',14,C.muted,400,'middle');this.text(x+50,y+46,'A2',14,C.muted,400,'middle');}
 lamp(x,y,tag,color){this.circle(x,y,23,'#fff',color);this.line(x-16,y-16,x+16,y+16,color,1.7);this.line(x-16,y+16,x+16,y-16,color,1.7);this.text(x,y-39,tag,19,color,700,'middle');}
 table(x,y,width,headers,rows,widths=null,size=15){const ws=widths||headers.map(()=>width/headers.length);this.rect(x,y,width,36,C.pale,C.grid);let xx=x;headers.forEach((h,i)=>{this.text(xx+10,y+25,h,size,C.blue,700);xx+=ws[i];});let yy=y+36;for(let j=0;j<rows.length;j++){const cells=rows[j].map((v,i)=>wrap(v,(ws[i]-20)/size));const h=Math.max(...cells.map(c=>c.length))*22+18;this.rect(x,yy,width,h,j%2?'#f8fafc':'#fff',C.grid,0.8);let xxx=x;cells.forEach((ls,i)=>{ls.forEach((v,k)=>this.text(xxx+10,yy+26+k*22,v,size,i===0?C.blue:C.ink,i===0?600:400));xxx+=ws[i];});yy+=h;}return yy;}
 finish(){const svg=`<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="1100" viewBox="0 0 1600 1100" role="img" aria-label="${E(this.title)}"><title>${E(this.id+' '+this.title)}</title><desc>${E(this.subtitle)}</desc><style>text{font-family:'Microsoft YaHei','Noto Sans CJK SC','PingFang SC',sans-serif} .wire:hover line{stroke:#cc5400;stroke-width:4} .wire:hover text{fill:#cc5400}</style>${this.a.join('')}</svg>`;const file=`${this.id}_${this.title.replaceAll(' / ','-').replaceAll(' ','')}.svg`;fs.writeFileSync(path.join(OUT,file),svg);drawings.push({id:this.id,title:this.title,subtitle:this.subtitle,file:'SVG/'+file,svg});}
}

export {Sheet,drawings,wires,record,C,E,DIR};

