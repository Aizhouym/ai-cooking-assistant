// Render saved, actual model outputs to document the final UI without another generation.
const fs=require('node:fs');
const {chromium}=require('playwright');
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,headless:true});
 const page=await browser.newPage({viewport:{width:1440,height:1050}});
 await page.goto('http://127.0.0.1:7860');
 await page.screenshot({path:'docs/review-home-desktop.png',fullPage:true});
 const report=JSON.parse(fs.readFileSync('evaluations/live-results.json','utf8'));
 for(const [index,name] of [[0,'tomato-egg'],[1,'vegan']]) {
  const item=report.records[index];
  await page.evaluate(item=>{
   state.mode=item.input.mode; state.ingredients=item.input.ingredients; state.activeRecipe=0;
   showResults(item.job.result,false);
  },item);
  await page.screenshot({path:`docs/review-${name}-desktop.png`,fullPage:true});
  await page.setViewportSize({width:390,height:844});
  await page.screenshot({path:`docs/review-${name}-mobile.png`,fullPage:true});
  await page.setViewportSize({width:1440,height:1050});
 }
 await browser.close();
 console.log('Saved five UI screenshots rendered from the recorded live outputs.');
})().catch(e=>{console.error(e);process.exit(1)});
