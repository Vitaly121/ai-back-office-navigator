/* Проверка раздела «Заявки» без браузера: балл, сроки, шаблоны, выгрузка */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const js=fs.readFileSync(__dirname+'/index.html','utf8').split('/* ЗАЯВКИ: рабочее место')[1].split('</script>')[0];
(async()=>{
 const el={addEventListener(){}},mem={};let captured;
 const c=vm.createContext({$:()=>el,cfg:{mode:'demo'},text:s=>String(s).replace(/[&<>"']/g,x=>'&#'+x.charCodeAt(0)+';'),plain:s=>s.toLowerCase(),store:{get:k=>mem[k]??null,set(k,v){mem[k]=JSON.parse(JSON.stringify(v))}},byId:id=>({id,name:'Операция '+id}),CASES:[{id:'kp',t:'Кейс'}],range:(a,b)=>a+'–'+b,visitFrom:()=>({source:'test'}),window:{},console,Date,JSON,Math,document:{createElement:()=>({click(){}})},URL:{createObjectURL:b=>{captured=b;return 'x'},revokeObjectURL(){}},Blob});
 vm.runInContext('/*'+js,c);const T=c.window.teamTest;T.loadDemo();
 assert.equal(T.leads.length,9);assert.equal(T.addWork('2026-12-25',1),'2026-12-28');assert.equal(T.addWork('2026-12-28',5),'2027-01-04');
 const L=o=>({role:'HR',stage:'request',request:null,...o});
 assert.equal(T.score(L({})),5);assert.equal(T.score(L({role:'Финансы',request:{score:81,timing:'В ближайший месяц',calc:'x',case:'y'}})),100);assert.equal(T.score(L({request:{score:null,timing:''}})),35);
 assert.equal(T.late({stage:'request',next_date:'2020-01-01'}),true);assert.equal(T.late({stage:'lost',next_date:'2020-01-01'}),false);
 for(const t of T.TPL){const s=T.fill(t[4]+t[5],T.leads[0]);assert.doesNotMatch(s,/[{}]/);assert.doesNotMatch(s,/undefined|null/)}
 assert.equal(T.TPL.filter(t=>t[3]).length,1);
 c.window.teamDemoAdd({interest:'Старт',timing:'Позже',phone:'',comment:'<img src=x onerror=1>',diagnosis:{score:50,scenarios:['rfq'],answers:null},case:{id:'kp',effect:[1,2]}},true);assert.equal(T.leads.length,10);assert.equal(T.leads[0].news,true);
 T.leads[0].name='=1+1';T.leads[0].company='<script>';assert.doesNotMatch(T.body(),/<script>/);T.setTab('board');assert.doesNotMatch(T.body(),/<script>/);T.setTab('funnel');assert.match(T.body(),/Источники/);
 const csv=T.csv();assert.match(csv,/"'=1\+1"/);assert.equal(csv.split('\n').length,11);
 console.log('PASS: заявки: балл, рабочие дни, шаблоны, экранирование, воронка и CSV');
})().catch(e=>{console.error(e);process.exit(1)});
