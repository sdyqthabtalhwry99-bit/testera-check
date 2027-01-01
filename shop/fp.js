// The certificate fingerprint: a line pattern computed from the record's hash. One changed character gives another pattern.
function testeraPrint(x,hash,X,Y,W,H,ink,dpr){const b=[];for(let i=0;i<hash.length;i+=2)b.push(parseInt(hash.slice(i,i+2),16));
 x.save();x.beginPath();x.rect(X,Y,W,H);x.clip();x.lineWidth=dpr||1.4;
 for(let l=0;l<9;l++){x.strokeStyle=ink;x.globalAlpha=.35+.07*(l%5);x.beginPath();const o=l*3%32;for(let i=0;i<=W;i+=2){const t=i/W*Math.PI*2;let y=0;for(let k=0;k<4;k++)y+=Math.sin(t*(2+b[(o+k)%32]%13)+b[(o+k+7)%32]/40)*(b[(o+k+13)%32]/255);x.lineTo(X+i,Y+H/2+y*H*.17+(l-4)*H*.045)}x.stroke()}
 x.globalAlpha=1;x.fillStyle=ink;for(let i=0;i<32;i++){const h=4+b[i]/255*H*.3;x.fillRect(X+(i+.5)*W/32-1.5,Y+H-h,3,h)}x.restore()}
