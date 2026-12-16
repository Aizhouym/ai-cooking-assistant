// UI regression checks use controlled API fixtures; live model checks are separate.
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const crypto = require('node:crypto');
const baseURL = process.env.COOK_TEST_URL || 'http://127.0.0.1:7860';
const sample = { title:'Tomato tofu soup',description:'A light soup',cuisine:'Chinese',minutes:15,servings:2,
  ingredients:[{name:'tomatoes',amount:'2'},{name:'tofu',amount:'200 g'}],steps:['Slice the tomatoes and tofu.','Simmer the tomatoes and tofu for 10 minutes.'],
  available:['tomatoes'],to_prepare:['tofu'],assumed_staples:[],calories_total:200,calories_per_serving:100,source_name:'Cook Tonight AI',equipment:['stovetop'] };
(async () => {
 const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,headless:true});
 const context = await browser.newContext({viewport:{width:390,height:844}});
 const page = await context.newPage();
 const errors=[]; page.on('pageerror', e => errors.push(e.message));
 const fulfill = (route,obj,status=200)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(obj)});
 try {
  const pixel = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j5aQAAAAASUVORK5CYII=','base64');
  await page.route('**/api/recipe-images/prepare',route => { const spec=route.request().postDataJSON(); return fulfill(route,{key:crypto.createHash('md5').update(spec.title).digest('hex'),status:'not_started'}); });
  await page.route(/\/api\/recipe-images\/[a-f0-9]+\/status$/,route => fulfill(route,{status:'ready',url:route.request().url().replace('/status','')}));
  await page.route(/\/api\/recipe-images\/[a-f0-9]+$/,route => route.fulfill({status:200,contentType:'image/png',body:pixel}));
  await page.goto(baseURL);
  await page.locator('#ingredient-text').fill('some vegetables');
  await page.locator('#analyze-button').click();
  await page.locator('#clarification').waitFor({state:'visible'});
  assert(await page.locator('#recommend-button').isDisabled());
  assert.equal(await page.locator('#ingredient-chips').innerText(),'No ingredients yet. Add some below.');
  await page.locator('#clarification-options button').first().click();
  await page.locator('#clarification-confirm').click();
  await page.locator('#new-ingredient').fill('eggs'); await page.locator('#add-ingredient').click();
  await page.locator('[data-cuisine="Chinese"]').click();
  let creates=0;
  await page.route('**/api/tasks', async route=>{ creates++; await fulfill(route,{id:'ui-fixture',status:'queued',stage:'Waiting for model'}); });
  for(const value of ['0','13','','1.5']) {
   await page.locator('#servings').fill(value); await page.locator('#recommend-button').click();
   assert(await page.locator('#servings-error').isVisible(),`field error for ${value}`);
   assert(await page.locator('#recipe-progress').isHidden());
  }
  assert.equal(creates,0,'invalid values never submit');
  await page.locator('#servings').fill('2');
  let polls=0;
  await page.route('**/api/tasks/ui-fixture',async route=>{
   if(route.request().method()==='DELETE') return fulfill(route,{id:'ui-fixture',status:'cancelled',stage:'Cancelled'});
   polls++;
   if(polls===1) return route.abort('internetdisconnected');
   await fulfill(route,{id:'ui-fixture',status:polls<3?'running':'succeeded',stage:'Creating recipes',result:{recipes:[sample,{...sample,title:'Tomato tofu skillet',steps:['Slice the tomatoes and tofu.','Cook the tomatoes and tofu in a pan.']}],warnings:[]}});
  });
  await page.locator('#recommend-button').click();
  await page.waitForFunction(()=>JSON.parse(localStorage.getItem('cook-tonight-kitchen-v2')).state.pending?.id==='ui-fixture');
  await page.reload();
  await page.locator('#step-3').waitFor({state:'visible',timeout:20000});
  assert(polls>=3,'reconnected to saved task');
  assert((await page.locator('#result-subtitle').innerText()).includes('Not used in this recipe: eggs'));
  await page.locator('.recipe-photo-image').waitFor({state:'visible'});
  assert((await page.locator('.recipe-photo-image').getAttribute('alt')).includes('Tomato tofu soup'));
  assert(!(await page.locator('.recipe-photo-image').getAttribute('src')).includes('recipe-tomato-egg'));
  await page.locator('.recipe-option').nth(1).click();
  assert.equal(await page.locator('.recipe-card h3').innerText(),'Tomato tofu skillet');
  await page.locator('.recipe-option').first().click();
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth),true,'no mobile page overflow');
  await page.locator('#favorite-recipe').click();
  await page.reload(); await page.locator('#step-3').waitFor({state:'visible'});
  assert.equal(await page.locator('#favorite-recipe').innerText(),'♥ Saved recipe');
  await page.locator('#cook-mode').click();
  assert((await page.locator('#cooking-counter').innerText()).includes('STEP 1 OF 2'));
  await page.locator('#next-step').click(); assert(await page.locator('#next-step').isDisabled());
  await page.locator('#timer-minutes').fill('0.1'); await page.locator('#timer-start').click();
  assert((await page.locator('#timer-display').innerText()).startsWith('0:0'));
  await page.waitForFunction(()=>document.getElementById('timer-display').textContent.includes('Timer finished'),{},{timeout:10000});
  await page.locator('#timer-stop').click();
  const photos=await page.evaluate(()=>{
    const r={source_name:'Cook Tonight AI',ingredients:[{name:'tomatoes'},{name:'eggs'}],steps:['Stir-fry in a pan.']};
    return ['Tomato Egg Stir-Fry','Steamed Tomato Eggs','Tomato Tofu Soup','Tomato Tofu Skewers'].map(title=>recipePhoto({...r,title,ingredients:title.includes('Tofu')?[{name:'tomatoes'},{name:'tofu'}]:r.ingredients}));
  });
  assert(photos.every(photo=>photo.kind==='generated'),'every custom recipe has its own generation path');
  await page.locator('[data-back="2"]').click();
  await page.unroute('**/api/tasks/ui-fixture');
  await page.route('**/api/tasks/ui-fixture',route=>fulfill(route,{id:'ui-fixture',status:route.request().method()==='DELETE'?'cancelled':'running',stage:'Creating recipes'}));
  await page.locator('#recommend-button').click(); await page.locator('#recipe-progress').waitFor({state:'visible'});
  assert(await page.locator('[data-back="1"]').isEnabled());
  await page.locator('#cancel-task').click(); await page.locator('#recipe-progress').waitFor({state:'hidden'});
  assert(await page.locator('#recommend-button').isEnabled());
  assert.equal(await page.evaluate(()=>JSON.parse(localStorage.getItem('cook-tonight-kitchen-v2')).state.pending),null);
  await page.unroute('**/api/tasks');
  await page.route('**/api/tasks',route=>fulfill(route,{detail:'Sign in again'},401));
  await page.locator('#recommend-button').click(); await page.locator('#message a').waitFor({state:'visible'});
  assert((await page.locator('#message').innerText()).includes('session expired'));
  assert((await page.locator('#ingredient-chips').innerText()).includes('tomatoes'));
  await page.unroute('**/api/tasks');
  // A fresh page independently checks the dish-name-only entry.
  const dishPage=await browser.newPage();
  dishPage.on('pageerror',e=>errors.push(e.message));
  await dishPage.goto(baseURL); await dishPage.locator('[data-mode="dish"]').click();
  await dishPage.locator('#dish-input').fill('Mapo tofu'); await dishPage.locator('#analyze-button').click();
  await dishPage.locator('#step-2').waitFor({state:'visible'});
  assert.equal(await dishPage.locator('#dish-name').inputValue(),'Mapo tofu');
  assert(!(await dishPage.locator('#confirm-description').innerText()).includes('Photo recognition'));
  assert.deepEqual(errors,[]);
  console.log('PASS: clarification, 0/13/blank/fractional servings, disconnected poll, refresh recovery, vegan summary/photo, mobile layout, favorites, cooking steps/timer, cancel/edit, expired login, dish-name-only entry.');
 } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exit(1)});
