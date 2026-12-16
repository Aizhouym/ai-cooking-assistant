const assert=require('node:assert/strict');
const {chromium}=require('playwright');
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,headless:true});
 const context=await browser.newContext({viewport:{width:390,height:844}});
 const page=await context.newPage();const errors=[];page.on('pageerror',e=>errors.push(e.message));
 try {
  await page.goto(process.env.COOK_TEST_URL || 'http://127.0.0.1:7860');
  await page.locator('#ingredient-text').fill('some meat, tomatoes');await page.locator('#analyze-button').click();
  await page.locator('.clarification-group').waitFor();
  assert((await page.locator('.clarification-group h4').innerText()).includes('meat'));
  assert((await page.locator('.clarification-group .chips').innerText()).includes('chicken'));
  assert(!(await page.locator('.clarification-group .chips').innerText()).includes('carrots'));
  await page.locator('#clarification-confirm').click();
  assert(await page.locator('#clarification').isVisible(),'tomatoes cannot silently resolve unknown meat');
  assert(await page.locator('#recommend-button').isDisabled());
  await page.getByRole('button',{name:'chicken',exact:true}).click();
  await page.reload();await page.locator('.clarification-group').waitFor();
  assert.equal(await page.getByRole('button',{name:'chicken',exact:true}).getAttribute('aria-pressed'),'true');
  await page.locator('#clarification-confirm').click();
  assert(await page.locator('#clarification').isHidden());
  assert((await page.locator('#ingredient-chips').innerText()).includes('chicken'));
  assert(!(await page.locator('#ingredient-chips').innerText()).includes('some meat'));
  await page.locator('[data-back="1"]').click();
  await page.locator('#ingredient-text').fill('some vegetables and some meat, rice');await page.locator('#analyze-button').click();
  await page.locator('.clarification-group').first().waitFor();
  assert.equal(await page.locator('.clarification-group').count(),2);
  await page.getByRole('button',{name:'beef',exact:true}).click();
  await page.locator('#clarification-confirm').click();assert(await page.locator('#clarification').isVisible());
  await page.locator('.clarification-group').first().getByRole('button',{name:'I do not have this item',exact:true}).click();
  await page.locator('#clarification-confirm').click();assert(await page.locator('#clarification').isHidden());
  assert((await page.locator('#ingredient-chips').innerText()).includes('beef'));
  assert((await page.locator('#ingredient-chips').innerText()).includes('rice'));
  await page.locator('[data-back="1"]').click();
  await page.locator('[data-mode="dish"]').click();await page.locator('#dish-input').fill('Mapo tofu');
  await page.locator('#ingredient-text').fill('');await page.locator('#analyze-button').click();await page.locator('#step-2').waitFor({state:'visible'});
  for(const cuisine of ['Italian','Indian','Japanese']) {
   await page.locator(`[data-cuisine="${cuisine}"]`).click();await page.locator('#cuisine-context').waitFor({state:'visible'});
   await page.waitForFunction(cuisine=>document.getElementById('cuisine-context').textContent.includes(`Selecting ${cuisine}`),cuisine);
   assert((await page.locator('#cuisine-context').innerText()).includes('alternative'));
   assert.equal(await page.evaluate(()=>buildPayload().preferences.cuisine),cuisine);
  }
  assert.deepEqual(errors,[]);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await page.screenshot({path:'docs/nov3-cuisine-adaptation-mobile.png',fullPage:true});
  console.log('PASS: meat-specific options, existing ingredients cannot bypass unanswered questions, answers survive reload, mixed categories resolve separately, cuisine adaptation note and transmitted selection for Italian/Indian/Japanese.');
 } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exit(1)});
