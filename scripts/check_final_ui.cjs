const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const crypto = require('node:crypto');
const fs = require('node:fs/promises');
const path = require('node:path');

(async () => {
 const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,headless:true});
 try {
  const page = await browser.newPage({viewport:{width:390,height:844}});
  const errors=[]; page.on('pageerror',error=>errors.push(error.message));
  const calls=new Map(), imageCalls=new Map(); let creates=0;
  const keyFor=title=>crypto.createHash('md5').update(title).digest('hex');
  const titles=['Legacy withheld frittata','Recovering baked eggs','Upgrading tomato eggs'];
  const [legacyKey,failedKey,upgradingKey]=titles.map(keyFor);
  const details=new Map(titles.map(title=>[keyFor(title),{title,generates:0,statusReads:0,phase:'initial'}]));
  let upgradeFinal=false;
  const ready=(key,extra={})=>({status:'ready',url:`/api/recipe-images/${key}?v=${key===upgradingKey&&upgradeFinal?'second':'first'}`,review:{accepted:false,confidence:0.2},updating:false,...extra});
  const json=(route,body,status=200)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(body)});
  // Route every request locally: this check neither depends on a running app nor starts GPU work.
  await page.route('**/*',async route=>{
   const url=new URL(route.request().url()), name=url.pathname;
   calls.set(name,(calls.get(name)||0)+1);
   if(name==='/') return route.fulfill({contentType:'text/html',body:await fs.readFile(path.join(__dirname,'../web/index.html'),'utf8')});
   if(name==='/static/app.js'||name==='/static/styles.css') return route.fulfill({contentType:name.endsWith('.js')?'application/javascript':'text/css',body:await fs.readFile(path.join(__dirname,'../web',path.basename(name)),'utf8')});
   if(name==='/api/health') return json(route,{model_connected:true,catalog_recipes:3});
   if(name==='/api/analyze') return json(route,{visible_ingredients:['tomatoes','eggs'],dish_candidates:[],clarification_items:[],note:''});
   if(name==='/api/tasks') {creates++;return json(route,{detail:'Servings must be a whole number from 1 to 12.',fields:[{field:'preferences.servings',message:'Servings must be a whole number from 1 to 12.'}]},422);}
   if(name==='/api/recipe-images/prepare') {
    const key=keyFor(route.request().postDataJSON().title);
    return json(route,{key,status:key===legacyKey?'withheld':key===failedKey?'failed':'ready',...(key===upgradingKey?ready(key,{updating:true}):{})});
   }
   const match=name.match(/^\/api\/recipe-images\/([a-f0-9]{32})(?:\/(status|generate))?$/);
   if(match) {
    const [,key,action]=match, item=details.get(key);
    if(action==='generate') {
     item.generates++;
     if(key===legacyKey&&item.generates===1) return json(route,{detail:'The image service is restarting.'},503);
     item.phase='queued'; return json(route,{status:'queued'});
    }
    if(action==='status') {
     item.statusReads++;
     if(key===upgradingKey) return json(route,ready(key,{updating:!upgradeFinal,generation_status:upgradeFinal?'complete':'checking'}));
     if(item.phase==='initial') return json(route,{status:key===legacyKey?'withheld':'failed'});
     if(key===legacyKey&&item.phase==='queued') {item.phase='reconnecting';return json(route,{detail:'Brief polling interruption.'},503);}
     item.phase='ready'; return json(route,ready(key));
    }
    const count=(imageCalls.get(key)||0)+1;imageCalls.set(key,count);
    if(key===failedKey&&count===1) return route.fulfill({status:503,body:'Transient image download interruption'});
    return route.fulfill({contentType:'image/svg+xml',body:`<svg xmlns="http://www.w3.org/2000/svg" width="640" height="420"><rect width="640" height="420" fill="${url.searchParams.get('v')==='second'?'#c49c56':'#e4c68d'}"/><circle cx="320" cy="210" r="150" fill="#f5eee1"/></svg>`});
   }
   return route.fulfill({status:404,body:'Mock endpoint not found'});
  });
  await page.goto('http://127.0.0.1:7860');
  await page.locator('#ingredient-text').fill('tomatoes, eggs');
  await page.locator('#analyze-button').click();
  await page.locator('[data-cuisine="Chinese"]').click();
  for(const value of ['0','-1','1.5','13','']) {
   await page.locator('#servings').fill(value);await page.locator('#recommend-button').click();
   assert(await page.locator('#servings-error').isVisible());
   assert(await page.locator('#recipe-progress').isHidden());
  }
  assert.equal(creates,0);
  await page.locator('#servings').fill('2');
  await page.locator('#max-minutes').evaluate(e=>e.value='');
  await page.locator('#recommend-button').click();assert(await page.locator('#max-minutes-error').isVisible());
  await page.locator('#max-minutes').selectOption('30');
  await page.locator('#max-extra').evaluate(e=>e.value='');
  await page.locator('#recommend-button').click();assert(await page.locator('#max-extra-error').isVisible());
  assert.equal(creates,0);
  await page.locator('#max-extra').selectOption('0');await page.locator('#recommend-button').click();
  await page.waitForFunction(()=>document.getElementById('servings-error').textContent.includes('Servings must'));
  assert.equal(creates,1);
  assert.equal(await page.evaluate(()=>state.pending),null);

  const recipes=titles.map(title=>({title,description:'Soft cooked eggs with tomatoes.',cuisine:'American',source_name:'Cook Tonight AI',minutes:25,servings:2,ingredients:[{name:'tomatoes',amount:'2',availability:'available'},{name:'eggs',amount:'2',availability:'available'}],steps:['Beat the eggs and chop the tomatoes.','Bake until the egg is set.'],calories_per_serving:94,calories_total:188,available:['tomatoes','eggs'],assumed_staples:[],to_prepare:[]}));
  await page.evaluate(recipes=>showResults({recipes,warnings:[]},false),recipes);
  // Rapid switches share the picker jobs rather than starting one loop for every media node.
  await page.evaluate(()=>{selectRecipe(1);selectRecipe(0);selectRecipe(1);selectRecipe(0);});
  await page.waitForFunction(()=>[...document.querySelectorAll('.recipe-option-image')].every(img=>!img.hidden&&img.naturalWidth>0),{},{timeout:25000});
  await page.waitForFunction(()=>!document.querySelector('.recipe-photo-image').hidden);
  assert.equal(details.get(legacyKey).generates,2,'one busy response is retried automatically');
  assert.equal(details.get(failedKey).generates,1,'legacy failure restarts without duplicate card/main jobs');
  assert.equal(details.get(upgradingKey).generates,0,'ready image remains usable despite a negative appearance review');
  assert.equal(calls.get('/api/recipe-images/prepare'),3,'picker and main share one prepared specification for each recipe');
  assert(imageCalls.get(failedKey)>=2,'image download failure is retried');
  assert.equal(await page.locator('.recipe-photo-badge').innerText(),'AI illustration');
  assert(!(await page.locator('#step-3').innerText()).match(/Recipe without photo|No matching image|No checked image|appearance check/i));
  assert((await page.locator('.photo-disclaimer').innerText()).includes('Appearance can vary'));

  // While review/refinement continues, keep the first picture and replace it when bytes change.
  await page.evaluate(()=>selectRecipe(2));
  await page.waitForFunction(()=>document.querySelector('.recipe-photo-image')?.src.includes('v=first'));
  assert(await page.locator('.recipe-photo .recipe-image-loading').isHidden());
  upgradeFinal=true;
  await page.waitForFunction(()=>document.querySelector('.recipe-photo-image')?.src.includes('v=second'),{},{timeout:8000});
  assert(await page.locator('.recipe-photo .recipe-image-loading').isHidden());
  await page.waitForFunction(()=>[...recipeMediaNodes].every(media=>media.node.isConnected));
  assert.equal(await page.evaluate(()=>recipeMediaNodes.size),4,'detached large media nodes are cleaned up after switching');
  for(const width of [390,1280]) {
   await page.setViewportSize({width,height:844});
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
   assert.equal(await page.locator('.recipe-option-image:visible').count(),3);
   assert.equal(await page.locator('.recipe-photo-image:visible').count(),1);
  }
  await page.setViewportSize({width:390,height:844});
  await fs.mkdir(path.join(__dirname,'../.runtime'),{recursive:true});
  await page.screenshot({path:path.join(__dirname,'../.runtime/always-illustrate-mobile.png'),fullPage:true});
  // A pending job loses its last subscriber when all recipe media are removed.
  const lonely={...recipes[0],title:'Detached pending illustration'};
  details.set(keyFor(lonely.title),{title:lonely.title,generates:0,statusReads:0,phase:'initial'});
  await page.evaluate(recipe=>showResults({recipes:[recipe],warnings:[]},false),lonely);
  await page.waitForFunction(()=>[...illustrationJobs.values()].some(job=>job.current?.status==='queued'));
  await page.evaluate(()=>{$('recipe-picker').replaceChildren();$('recipe-list').replaceChildren();});
  await page.waitForFunction(()=>recipeMediaNodes.size===0);
  await page.waitForFunction(()=>[...new Set(illustrationJobs.values())].every(job=>!job.running));
  const detachedReads=details.get(keyFor(lonely.title)).statusReads;
  await page.waitForTimeout(2200);
  assert.equal(details.get(keyFor(lonely.title)).statusReads,detachedReads,'detached media stops polling');
  assert.deepEqual(errors,[]);
  console.log('PASS: input validation, automatic withheld/failed/busy recovery, image download retry, negative-review image display, shared jobs, upgrades, detached cleanup, mobile/desktop layouts.');
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exit(1);});
