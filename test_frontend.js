/* Dependency-free fixture tests for our browser logic; no network or browser dependency. */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const html=fs.readFileSync(__dirname+'/index.html','utf8');const js=html.split('<script>')[1].split('</script>')[0];
const fields=['qty','before','after','review','adoption','rate','cash','capex','opex'];
const qnames=['volume','data','platform','owner','measure','rules','shadow','skills','integration','quality'];
function fixture(mode='demo'){
 const E=(a={})=>({...{value:'',checked:false,disabled:false,hidden:false,textContent:'',innerHTML:'',attrs:{},dataset:{},classList:{toggle(){}},addEventListener(){},setAttribute(k,v){this.attrs[k]=v},append(){}},...a});
 const el={};for(const id of html.matchAll(/\bid="([^"]+)"/g))el[id[1]]=E();
 el.diagnosticOut.innerHTML='INITIAL';
 for(const field of fields){const fieldMarkup=html.match(new RegExp('<input[^>]+id="'+field+'"[^>]+>'))[0];const e=el[field];for(const k of ['value','min','max'])e[k]=fieldMarkup.match(new RegExp(k+'="([^"]+)"'))[1];Object.defineProperty(e,'valueAsNumber',{get(){return this.value===''?NaN:Number(this.value)}})}
 const leadButton=E(),requestButton=E(); const leadFields=Object.fromEntries(['name','company','email','role','consent'].map(k=>[k,E()]));
 const requestFields={interest:E({value:'Старт'}),consent:E()}; const functions=['finance','procurement','hr','legal','service'].map((value,i)=>E({value,checked:false})); const diagFields=Object.fromEntries(qnames.map(k=>[k,E({value:'1'})]));
 const mkform=(id,fields,button,defaults)=>Object.assign(el[id],{elements:Object.assign(fields,{namedItem:k=>fields[k]}),querySelector:()=>button,reset(){for(const k of Object.keys(defaults))Object.assign(fields[k],defaults[k]);}});
 mkform('leadForm',leadFields,leadButton,Object.fromEntries(Object.keys(leadFields).map(k=>[k,{value:'',checked:false}])));
 mkform('requestForm',requestFields,requestButton,{interest:{value:'Старт'},consent:{checked:false}});
 mkform('diagnosticForm',diagFields,E(),Object.fromEntries(qnames.map(k=>[k,{value:'1'}])));
 const reset=el.diagnosticForm.reset.bind(el.diagnosticForm);el.diagnosticForm.reset=()=>{reset();functions.forEach((f,i)=>f.checked=false)};el.diagnosticForm.requestSubmit=()=>el.diagnosticForm.onsubmit({preventDefault(){}});
 const nodes={'.section':['diagnosis','catalog','calc','consult'].map(id=>Object.assign(el[id],{id})), '[data-tab]':['diagnosis','catalog','calc','consult'].map(tab=>E({dataset:{tab}}))};
 const document={querySelector:s=>s==='#leadForm button[type=submit]'?leadButton:s==='#requestForm button[type=submit]'?requestButton:s==='#leadForm input[type=checkbox]'?leadFields.consent:el[s.slice(1)],querySelectorAll:s=>s==='#functions input'?functions:s==='#functions input:checked'?functions.filter(e=>e.checked):s==='#leadForm input,#leadForm select,#leadForm button'?[...Object.values(leadFields).filter(e=>e&&typeof e==='object'),leadButton,el.demoFill]:s==='#leadForm input:not([type=checkbox]),#leadForm select'?Object.values(leadFields).filter(e=>e&&typeof e==='object'&&e!==leadFields.consent):nodes[s]||[],addEventListener(){},createElement:()=>E()};
 let logoutFails=false,requestResolvers=[],apiCalls=[];
 const fetch=async (url,options)=>{apiCalls.push(url);if(url==='/api/config')return {ok:true,json:async()=>({mode:'live',privacy_text:'Synthetic',privacy_url:'https://example.invalid/privacy'})};if(url==='/api/session')return {ok:true,json:async()=>({ok:false})};if(url==='/api/logout'&&logoutFails)throw Error('Network failed');if(url==='/api/request')await new Promise(r=>requestResolvers.push(r));return {ok:true,json:async()=>({ok:true})}};
 const ctx=vm.createContext({document,window:{scrollTo(){},print(){}},location:{protocol:mode==='live'?'https:':'file:'},FormData:function(){return Object.entries(diagFields).filter(([k])=>qnames.includes(k)).map(([k,v])=>[k,v.value])},fetch,console});
 const run=expr=>vm.runInContext(expr,ctx);el.print=E();el.pkg.value='0';el.filterFunction.value='all';el.filterWeeks.value='all';run(js);
 return {el,run,leadFields,leadButton,requestButton,requestFields,functions,diagFields,requestResolvers,apiCalls,setLogoutFails(v){logoutFails=v},async demoEnter(){el.demoFill.onclick();await el.leadForm.onsubmit({preventDefault(){},currentTarget:el.leadForm})}};
}
(async()=>{
 let f=fixture();assert.equal(f.leadButton.disabled,true);await f.demoEnter();assert.equal(f.el.app.hidden,false);
 f.el.demoAnswers.onclick();assert.equal((f.el.diagnosticOut.innerHTML.match(/class="result-card"/g)||[]).length,3);assert.match(f.el.diagnosticOut.innerHTML,/80%/);
 f.functions.forEach(e=>e.checked=e.value==='legal');f.el.diagnosticForm.requestSubmit();assert.equal((f.el.diagnosticOut.innerHTML.match(/class="result-card"/g)||[]).length,2);assert.doesNotMatch(f.el.diagnosticOut.innerHTML,/Дополнительный пример вне/);
 f.functions.forEach(e=>e.checked=false);f.el.diagnosticForm.requestSubmit();assert.match(f.el.diagError.textContent,/Выберите/);assert.equal(f.el.diagnosticOut.innerHTML,'INITIAL');
 f.run('selectScenario("supplier")');assert.match(f.el.calcResults.innerHTML,/44/);assert.match(f.el.calcResults.innerHTML,/79[\u00a0\u202f ]200/);
 f.el.qty.value='1000001';f.run('calculate()');assert.match(f.el.calcResults.innerHTML,/приостановлен/);assert.equal(f.el.qty.attrs['aria-invalid'],'true');assert.equal(f.el.print.disabled,true);
 f.el.qty.value='';f.run('calculate()');assert.match(f.el.calcResults.innerHTML,/приостановлен/);f.el.qty.value='80.5';f.run('calculate()');assert.match(f.el.calcResults.innerHTML,/приостановлен/);
 f.el.qty.value='160';f.run('calculate()');assert.equal(f.el.print.disabled,false);assert.match(f.el.calcResults.innerHTML,/88/);assert.match(f.el.calcResults.innerHTML,/158[\u00a0\u202f ]400/);
 f.el.pkg.value='1000000';f.run('calculate()');assert.match(f.el.calcResults.innerHTML,/−/);f.el.pkg.value='0';assert.deepEqual(JSON.parse(f.run('JSON.stringify(cardsFile(["supplier","contract"]).cards.map(c=>c.function))')),['Закупки','Юридическая функция']);f.el.qty.value='77';f.run('calculate()');await f.el.leave.onclick();await f.demoEnter();assert.equal(f.el.diagnosticOut.innerHTML,'INITIAL');assert.equal(Number(f.el.qty.value),80);assert.equal(f.el.diagError.textContent,'');
 // несколько операций: суммы по операциям, общие затраты один раз, ручные затраты сохраняются
 let p3=fixture();await p3.demoEnter();p3.run('setOps(["supplier","contract","monthly"])');const calc=x=>JSON.parse(p3.run('JSON.stringify('+x+')'));
 let one=['supplier','contract','monthly'].map(id=>calc('compute({ops:[{id:"'+id+'",...Object.fromEntries(Object.entries(newOp("'+id+'").vals).map(([k,v])=>[k,Number(v)]))}],capex:0,opex:0,pkg:0})'));let all=calc('compute(readCalc())');
 assert.equal(Math.round(all.cash),Math.round(one.reduce((a,x)=>a+x.cash,0)));assert.equal(Number(p3.el.capex.value),340000);assert.equal(Number(p3.el.opex.value),15000);assert.equal(Math.round(all.year),Math.round(12*(all.cash-15000)-340000));assert.match(p3.el.calcResults.innerHTML,/Первичный анализ договора/);
 p3.run('addOp("invoice")');assert.equal(calc('ops.length'),3);p3.el.qty.value='';p3.run('calculate()');p3.run('syncOp();showOp(1);calculate()');assert.match(p3.el.calcResults.innerHTML,/приостановлен/);p3.run('removeOp(0)');assert.equal(calc('ops.map(o=>o.id).join()'),'contract,monthly');assert.doesNotMatch(p3.el.calcResults.innerHTML,/приостановлен/);assert.equal(Number(p3.el.capex.value),220000);
 p3.el.opex.value='50000';p3.run('costsEdited=true;addOp("supplier")');assert.equal(p3.el.opex.value,'50000');await p3.el.leave.onclick();assert.equal(calc('ops.length'),1);
 // кейсы: 18 штук, все поля заполнены, эффект совпадает с моделью
 const cs=JSON.parse(p3.run('JSON.stringify(CASES.map(c=>({id:c.id,b:c.b,e:caseEffect(c),ok:!!(c.t&&c.what&&c.text&&c.check&&c.p.every(q=>q.n&&q.u&&q.v.every(Number.isFinite)))})))'));
 assert.equal(cs.length,18);assert(cs.every(c=>c.ok&&c.e[0]>0&&c.e[0]<=c.e[1]));assert.equal(new Set(cs.map(c=>c.b)).size,5);
 const near=(id,a,b)=>{const e=cs.find(c=>c.id===id).e;assert(Math.abs(e[0]-a)<.01&&Math.abs(e[1]-b)<.01)};near('kp',5,10);near('shifts',6,12);near('penalty',2.4,4.8);near('mro',4.6,6.64);near('wagon',2.97,5.54);near('demand',4.4,6.08);near('contract',.6,1.28);
 // заявка: кейс и расчёт прикладываются, удаляются и попадают в запрос
 p3.run('CASES.find(c=>c.id==="kp").p.forEach((q,i)=>{})');p3.run('attCase={id:"kp",values:[[2500,2500],[0.5,1]],effect:[12.5,25]};setOps(["supplier"]);attachCalc()');
 assert.match(p3.el.diagNote.innerHTML,/12,5–25/);assert.match(p3.el.diagNote.innerHTML,/Ваши цифры: Закупки/);assert.match(p3.el.diagNote.innerHTML,/Расчёт калькулятора/);
 let body=JSON.parse(p3.run('JSON.stringify(requestBody("Старт"))'));assert.equal(body.case.id,'kp');assert.equal(body.calc.ops[0].values.length,7);assert.equal(body.diagnosis,undefined);
 p3.run('attCase=null;changed()');assert.doesNotMatch(p3.el.diagNote.innerHTML,/Кейс «/);await p3.el.leave.onclick();assert.equal(p3.run('attCalc'),null);assert.equal(p3.el.diagNote.hidden,true);
 // кейсы до регистрации: четыре карточки, выбранный кейс после входа попадает в заявку
 let t=fixture();assert.equal((t.el.teasers.innerHTML.match(/data-case=/g)||[]).length,4);t.el.access.scrollIntoView=()=>{};
 t.run('attCase={id:"mro",values:CASES.find(c=>c.id==="mro").p.map(q=>q.v),effect:[4.6,6.64]};showDiagNote();showLeadNote()');assert.equal(t.el.leadNote.hidden,false);await t.demoEnter();assert.equal(t.run('currentTab'),'consult');assert.match(t.el.diagNote.innerHTML,/Складские остатки/);await t.el.leave.onclick();assert.equal(t.el.leadNote.hidden,true);await t.demoEnter();assert.equal(t.run('currentTab'),'diagnosis');
 // диагностика без регистрации: виден один сценарий, раздел с расчётом просит доступ, после входа открыто всё
 let g=fixture();g.el.gateDialog.showModal=()=>{g.el.gateDialog.open=true};g.el.gateDialog.close=()=>{g.el.gateDialog.open=false};g.run('startGuest()');assert.equal(g.el.app.hidden,false);
 g.functions.forEach(e=>e.checked=['finance','procurement','legal'].includes(e.value));g.el.diagnosticForm.requestSubmit();assert.equal((g.el.diagnosticOut.innerHTML.match(/class="result-card"/g)||[]).length,1);assert.match(g.el.diagnosticOut.innerHTML,/data-gate/);
 g.run('setTab("calc")');assert.equal(g.el.gateDialog.open,true);assert.equal(g.run('currentTab'),'diagnosis');await g.demoEnter();assert.equal(g.el.gateDialog.open,false);assert.equal(g.run('currentTab'),'calc');assert.equal((g.el.diagnosticOut.innerHTML.match(/class="result-card"/g)||[]).length,3);
 // с капчей форма остаётся на странице, а не в окне
 {let k=fixture();k.el.gateDialog.showModal=()=>{throw Error('окно')};let seen=0;k.el.access.scrollIntoView=()=>{seen++};k.run('cfg.captcha="key";startGuest();setTab("calc")');assert.equal(seen,1);assert.equal(k.el.landing.hidden,false);assert.equal(k.run('wantTab'),'calc')}
 // ответы меняют подбор: при плохих условиях предлагаются операции, которым не нужны данные и среда
 const pickIds=v=>g.run('pick(["finance","procurement","hr","legal","service"],Object.fromEntries(QUIZ.map(q=>[q[0],'+v+']))).map(s=>s.id).join()');assert(pickIds(0)!==pickIds(2),pickIds(0)+' = '+pickIds(2));assert.match(pickIds(0),/rfq/);
 // подсказка продукта: шесть наборов ответов, правило ТЗ
 for(const[set,want]of [[{},'Комплекс'],[{owner:0},'Старт'],[{platform:0},'Стандарт'],[{rules:0},'Стандарт'],[{owner:1},'Старт'],[{measure:0},'Старт']]){const v={...Object.fromEntries(qnames.map(k=>[k,2])),...set};assert.equal(g.run('packOf('+JSON.stringify(v)+')[0]'),want,JSON.stringify(set))}
 assert.equal(g.run('QUIZ.length'),10);assert.doesNotMatch(html,/[Пп]акет|быстры[ех] побед|спонсор|[Сс]тейкхолдер/);
 // цена продукта: выбор подставляет число, его можно изменить, пустое значение останавливает расчёт
 g.el.pkgName.value='Стандарт';g.el.pkgName.onchange();assert.equal(g.el.pkg.value,g.run('String(PACK_PRICE["Стандарт"]||0)'));g.el.pkgName.value='';g.el.pkgName.onchange();assert.equal(g.el.pkg.value,'0');
 // счётчик: без номера и без согласия ничего не загружается
 g.run('goal("x")');assert.equal(g.run('statOn'),false);
 // первый год с выходом на полное использование за три месяца: месяц из двенадцати теряется целиком
 assert.equal(g.run('Math.round(rampYear({opex:10000,capex:120000,pkg:0},{cash:31680}))'),11*31680-120000-120000);
 // правка ответов снимает старый итог с заявки до нового прохождения
 g.run('showDiagNote()');assert.match(g.el.diagNote.innerHTML,/Итог диагностики/);g.el.quizEdit.onclick();assert.equal(g.run('lastDiag'),null);assert.equal(g.el.diagNote.hidden,true);g.el.diagnosticForm.requestSubmit();
 // отчёт собирается и не содержит контактов
 g.run('calcTouched=true;setTab("report")');assert.match(g.el.reportBody.innerHTML,/Готовность: 50%/);assert.match(g.el.reportBody.innerHTML,/Расчёт эффекта/);assert.doesNotMatch(g.el.reportBody.innerHTML,/example\.invalid|Анна/);
 let l=fixture('live');await new Promise(r=>setImmediate(r));assert.equal(l.leadButton.disabled,false);assert.equal(l.el.demoFill.hidden,true);assert.equal(l.run('modeReady'),true);
 l.leadFields.name.value='Test';l.leadFields.company.value='Demo';l.leadFields.email.value='demo@example.invalid';l.leadFields.role.value='Финансы';l.leadFields.consent.checked=true;await l.el.leadForm.onsubmit({preventDefault(){},currentTarget:l.el.leadForm});assert.equal(l.el.app.hidden,false);
 l.setLogoutFails(true);await l.el.leave.onclick();assert.equal(l.el.app.hidden,false);assert.match(l.el.logoutError.textContent,/Не удалось/);
 l.requestFields.consent.checked=true;let p=l.el.requestForm.onsubmit({preventDefault(){},currentTarget:l.el.requestForm});assert.equal(l.requestButton.disabled,true);l.setLogoutFails(false);await l.el.leave.onclick();assert.equal(l.el.app.hidden,true);l.requestResolvers[0]();await p;assert.equal(l.el.requestStatus.textContent,'');assert.equal(l.requestButton.disabled,false);
 console.log('PASS: synthetic DOM logic for contact gate, 10-question scoring, product hint, scoped recommendations, default/doubled calculator, invalid value handling, logout reset/failure and stale request response. Real browser not exercised by this fixture.');
})().catch(err=>{console.error(err);process.exit(1)});
