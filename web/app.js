const $ = (id) => document.getElementById(id);
const state = { mode: 'pantry', image: null, imageUrl: null, ingredients: [], dishCandidates: [], recipes: [], activeRecipe: 0, step: 1, clarification: [], analysisSource: 'text', warnings: [], pending: null, clarificationAnswers: {}, clarificationQuestions: [] };
const STORAGE_KEY = 'cook-tonight-kitchen-v2';
let kitchenID;
try { kitchenID = localStorage.getItem('cook-tonight-id') || crypto.randomUUID(); localStorage.setItem('cook-tonight-id', kitchenID); }
catch { kitchenID = crypto.randomUUID(); }
let notebook = { recent: [], favorites: [] };
let generationVersion = 0;
let cookingStep = 0;
let timerInterval = null;
let timerDeadline = null;
const preferenceIDs = ['servings', 'max-minutes', 'diet', 'taste', 'allergies', 'excluded', 'custom-cuisine', 'max-extra'];

function preferencesSnapshot() {
  return Object.fromEntries(preferenceIDs.map(id => [id, $(id).value]).concat([
    ['cuisine', document.querySelector('.cuisine-choice.selected')?.dataset.cuisine ?? null],
    ['equipment', [...document.querySelectorAll('#equipment-choices input:checked')].map(x => x.value)]
  ]));
}

function persist() {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      state: { ...state, image: null, imageUrl: null }, preferences: preferencesSnapshot(),
      input: $('ingredient-text').value, dishInput: $('dish-input').value, dishName: $('dish-name').value, notebook,
    }));
  } catch { /* The current session still works when browser storage is unavailable. */ }
}

function applyPreferences(values) {
  for (const id of preferenceIDs) if (values?.[id] != null) $(id).value = values[id];
  if (values?.cuisine != null) selectCuisine(values.cuisine);
  if (values?.equipment) for (const input of document.querySelectorAll('#equipment-choices input')) input.checked = values.equipment.includes(input.value);
}

function showError(error) {
  if (error.name === 'AbortError') return;
  for (const issue of error.fields || []) {
    const id = {'preferences.servings':'servings', 'preferences.max_minutes':'max-minutes', 'preferences.max_extra_ingredients':'max-extra', 'preferences.taste':'taste', 'preferences.cuisine':'custom-cuisine'}[issue.field];
    if (id) fieldError(id,issue.message);
  }
  showMessage(`${error.message}${error.requestID ? ` Request: ${error.requestID}.` : ''}`);
  if (error.status === 401) {
    const link = element('a', 'message-action', 'Sign in again');
    link.href = '/_share/login?next=%2F';
    $('message').append(' ', link);
  } else if (state.pending) {
    const retry = element('button', 'message-action', 'Reconnect to saved task');
    retry.type = 'button'; retry.addEventListener('click', () => resumeTask());
    $('message').append(' ', retry);
  }
}

let recipeProgressTimer = null;

function showMessage(text) {
  const box = $('message');
  box.textContent = text;
  box.hidden = !text;
  if (text) box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function setStep(step) {
  state.step = step;
  for (let number = 1; number <= 3; number++) {
    $(`step-${number}`).hidden = number !== step;
    const item = document.querySelector(`[data-progress="${number}"]`);
    item.classList.toggle('active', number === step);
    item.classList.toggle('done', number < step);
  }
  showMessage('');
  window.scrollTo({ top: 0, behavior: 'smooth' });
  persist();
}

async function api(path, options = {}) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), path === '/api/analyze' ? 195000 : 15000);
  try {
    const response = await fetch(path, { ...options, signal: controller.signal, headers: { 'X-Kitchen-ID': kitchenID, ...options.headers } });
    const requestID = response.headers.get('X-Request-ID');
    if (response.status === 401 || response.url.includes('/_share/login')) {
      throw Object.assign(new Error('Your demo session expired. Sign in again; your inputs and saved task will be kept.'), { status: 401, requestID });
    }
    let body;
    try { body = await response.json(); }
    catch { throw Object.assign(new Error('The sharing connection returned an incomplete response. Your inputs are saved; please reconnect or retry.'), { requestID }); }
    if (!response.ok) {
      const detail = typeof body.detail === 'string' ? body.detail : 'Please check your inputs and try again.';
      throw Object.assign(new Error(detail), { fields:body.fields, status: response.status, requestID: body.request_id || requestID });
    }
    return body;
  } catch (error) {
    if (error.name === 'AbortError') throw new Error('The connection timed out. Your inputs are saved. Recipe tasks continue on the server; reconnect to retrieve them.');
    if (error instanceof TypeError) throw new Error('The connection was interrupted. Check your internet connection. Your inputs and recipe task are saved.');
    throw error;
  } finally { clearTimeout(timeout); }
}

async function checkModel() {
  const status = $('model-status');
  try {
    const health = await api('/api/health');
    status.className = `status ${health.model_connected ? 'connected' : 'disconnected'}`;
    status.lastElementChild.textContent = health.model_connected
      ? `${health.catalog_recipes} recipes · Qwen ready`
      : `${health.catalog_recipes} recipes · Qwen offline`;
  } catch {
    status.className = 'status disconnected';
    status.lastElementChild.textContent = 'Service unavailable';
  }
}

function setMode(mode) {
  state.mode = mode;
  for (const button of document.querySelectorAll('.mode-option')) {
    button.classList.toggle('selected', button.dataset.mode === mode);
  }
  $('dish-input-wrap').hidden = mode !== 'dish';
  $('ingredient-input-label').textContent = mode === 'dish' ? 'Ingredients you already have' : 'Or enter ingredients';
  $('text-hint').textContent = mode === 'dish' ? '(optional)' : '(list your main ingredients)';
  $('ingredient-text').placeholder = mode === 'dish' ? 'For example: tomatoes, eggs' : 'For example: tomatoes, eggs, onions, rice';
  showMessage('');
}

function selectCuisine(value) {
  for (const button of document.querySelectorAll('.cuisine-choice')) {
    const selected = button.dataset.cuisine === value;
    button.classList.toggle('selected', selected);
    button.setAttribute('aria-pressed', String(selected));
  }
  $('custom-cuisine-wrap').hidden = value !== 'other';
  if (value === 'other') $('custom-cuisine').focus();
  showMessage(''); updateCuisineContext(); persist();
}

function chosenCuisine() {
  const selected = document.querySelector('.cuisine-choice.selected');
  if (!selected) return null;
  return selected.dataset.cuisine === 'other' ? $('custom-cuisine').value.trim() : selected.dataset.cuisine;
}

function setImage(file) {
  if (!file) return;
  if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) return showMessage('Please upload a JPG, PNG, or WebP image.');
  if (file.size > 10 * 1024 * 1024) return showMessage('Images must be 10 MB or smaller.');
  if (state.imageUrl) URL.revokeObjectURL(state.imageUrl);
  state.image = file;
  state.imageUrl = URL.createObjectURL(file);
  $('preview-image').src = state.imageUrl;
  $('drop-empty').hidden = true;
  $('drop-preview').hidden = false;
  showMessage('');
}

function addIngredient(value) {
  const item = value.trim();
  if (!item) return;
  if (clarificationQuestion(item)) {
    state.clarification = [...new Set([...state.clarification, item])];
    renderClarification(); persist();
    return showMessage('Please specify this ingredient in the question above.');
  }
  if (state.ingredients.length >= 40) return showMessage('You can confirm up to 40 ingredients. Remove one before adding another.');
  if (!state.ingredients.some((existing) => existing.toLocaleLowerCase() === item.toLocaleLowerCase())) {
    state.ingredients.push(item.slice(0, 80));
  }
  renderIngredients();
  persist();
}

function renderIngredients() {
  const container = $('ingredient-chips');
  container.replaceChildren();
  if (!state.ingredients.length) {
    const empty = document.createElement('span');
    empty.className = 'fine-print';
    empty.textContent = 'No ingredients yet. Add some below.';
    container.append(empty);
  }
  for (const name of state.ingredients) {
    const chip = document.createElement('span');
    chip.className = 'chip';
    const label = document.createElement('span'); label.textContent = name;
    const remove = document.createElement('button');
    remove.type = 'button'; remove.textContent = '×'; remove.setAttribute('aria-label', `Remove ${name}`);
    remove.addEventListener('click', () => { state.ingredients = state.ingredients.filter((item) => item !== name); renderIngredients(); persist(); });
    chip.append(label, remove);
    container.append(chip);
  }
}

function renderDishCandidates() {
  const wrap = $('dish-choice-wrap');
  wrap.hidden = state.mode !== 'dish';
  if (wrap.hidden) return;
  const container = $('dish-choices');
  container.replaceChildren();
  for (const candidate of state.dishCandidates) {
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'dish-choice'; button.textContent = candidate.name;
    button.title = candidate.reason || '';
    button.classList.toggle('selected', candidate.name === $('dish-name').value);
    button.addEventListener('click', () => { $('dish-name').value = candidate.name; renderDishCandidates(); });
    container.append(button);
  }
}

const foodCategories = [
  ['meat', /\bmeats?\b/i, 'What kind of meat do you have?', ['chicken','beef','pork','lamb','turkey','duck']],
  ['seafood', /\b(?:fish|seafood)\b/i, 'Which fish or seafood do you have?', ['salmon','cod','tuna','shrimp','mussels']],
  ['protein', /\bproteins?\b/i, 'Which protein ingredients do you have?', ['chicken','eggs','tofu','beans','lentils']],
  ['vegetables', /\b(?:vegetables?|veggies|greens|produce)\b/i, 'Which vegetables do you have?', ['tomatoes','carrots','broccoli','spinach','onions','potatoes']],
  ['fruit', /\bfruits?\b/i, 'Which fruit do you have?', ['apples','bananas','oranges','berries','lemons']],
  ['grain', /\b(?:grains?|starches|carbs?)\b/i, 'Which grains or starches do you have?', ['rice','pasta','bread','oats','potatoes']],
  ['dairy', /\bdairy\b/i, 'Which dairy ingredients do you have?', ['milk','yogurt','cheddar cheese','butter']],
  ['herbs', /\b(?:herbs?|seasonings?)\b/i, 'Which herbs or seasonings do you have?', ['parsley','cilantro','basil','cumin','paprika']],
];
function clarificationQuestion(item) {
  if (!/^(?:(?:some|a few|mixed|assorted|various|fresh|frozen|leftover|other)\s+)*(?:vegetables?|veggies|greens|produce|fruits?|meats?|proteins?|fish|seafood|dairy|grains?|starches|carbs?|food|ingredients?|stuff|things|herbs?|seasonings)(?:\s+.*)?$/i.test(item)) return null;
  const found = foodCategories.find(x => x[1].test(item));
  return { input:item, category:found?.[0] || 'ingredients', question:found?.[2] || 'Which specific ingredients do you have?', options:found?.[3] || ['tomatoes','eggs','chicken','rice','tofu'] };
}
function renderClarification() {
  $('clarification').hidden = !state.clarification.length;
  $('recommend-button').disabled = !!state.clarification.length;
  state.clarificationAnswers ||= {};
  $('clarification-question').textContent = 'Choose the specific foods you have for each description. Nothing is assumed until you confirm.';
  $('clarification-options').replaceChildren();
  for (const raw of state.clarification) {
    const question = state.clarificationQuestions?.find(x => x.input === raw) || clarificationQuestion(raw) || { question:'Which specific ingredients do you have?', options:[] };
    const group = element('div', 'clarification-group');
    group.dataset.input = raw;
    group.append(element('h4', '', question.question), element('p', 'fine-print', `You entered: “${raw}”`));
    const answer = state.clarificationAnswers[raw] ||= { selected:[], skipped:false };
    const choices = element('div', 'chips');
    for (const name of [...new Set([...question.options, ...answer.selected])]) {
      const button = element('button', 'dish-choice', name); button.type = 'button';
      button.classList.toggle('selected', answer.selected.includes(name));
      button.setAttribute('aria-pressed', String(answer.selected.includes(name)));
      button.addEventListener('click', () => {
        answer.selected = answer.selected.includes(name) ? answer.selected.filter(x => x !== name) : [...answer.selected,name];
        answer.skipped = false; renderClarification(); persist();
      });
      choices.append(button);
    }
    const row = element('div', 'add-row');
    const input = element('input'); input.type = 'text'; input.placeholder = 'Another specific food'; input.setAttribute('aria-label', `Specify ${raw}`);
    const add = element('button', '', 'Add'); add.type = 'button';
    const apply = () => {
      const names = splitList(input.value);
      if (!names.length || names.some(x => clarificationQuestion(x))) return showMessage('Name a specific food, such as chicken or carrots.');
      answer.selected = [...new Set([...answer.selected,...names])]; answer.skipped = false;
      renderClarification(); persist();
    };
    add.addEventListener('click', apply); input.addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); apply(); } });
    row.append(input, add);
    const skip = element('button', 'text-button', answer.skipped ? '✓ This item is not in my pantry' : 'I do not have this item'); skip.type = 'button';
    skip.addEventListener('click', () => { answer.skipped = true; answer.selected = []; renderClarification(); persist(); });
    group.append(choices,row,skip); $('clarification-options').append(group);
  }
}
let cuisineContextVersion = 0;
async function updateCuisineContext() {
  const version = ++cuisineContextVersion;
  const note = $('cuisine-context'); if (!note) return;
  note.hidden = true;
  if (state.mode !== 'dish' || !chosenCuisine() || !$('dish-name').value.trim()) return;
  try {
    const result = await api(`/api/dish-context?dish_name=${encodeURIComponent($('dish-name').value.trim())}&cuisine=${encodeURIComponent(chosenCuisine())}`);
    if (version === cuisineContextVersion) { note.textContent = result.note; note.hidden = !result.note; }
  } catch { /* Generation will still report a precise request error if needed. */ }
}

function updateConfirmation() {
  $('confirm-description').textContent = state.analysisSource === 'photo'
    ? 'Photo recognition can miss things. Check and edit the visible ingredients before continuing.'
    : 'Check your ingredient list and preferences before continuing. Required amounts will be shown in each recipe.';
  $('ingredient-heading').textContent = state.mode === 'dish' && state.analysisSource === 'photo' ? 'Ingredients visible in the photo' : 'Ingredients you have';
  renderIngredients(); renderDishCandidates(); renderClarification(); updateCuisineContext();
}

async function analyze() {
  if (state.mode === 'dish' && !state.image && !$('dish-input').value.trim()) return showMessage('Enter a dish name or upload a photo of the dish.');
  if (state.mode === 'pantry' && !state.image && !$('ingredient-text').value.trim()) return showMessage('Please upload a photo or enter ingredients you have.');
  const button = $('analyze-button');
  button.disabled = true; button.firstChild.textContent = 'Analyzing… ';
  showMessage(''); persist();
  try {
    const form = new FormData();
    form.append('mode', state.mode);
    form.append('text', $('ingredient-text').value);
    form.append('dish_name', $('dish-input').value);
    if (state.image) form.append('image', state.image);
    const result = await api('/api/analyze', { method: 'POST', body: form });
    state.ingredients = result.visible_ingredients || [];
    state.dishCandidates = result.dish_candidates || [];
    state.clarification = result.clarification_items || [];
    state.clarificationQuestions = result.clarification_questions || [];
    state.clarificationAnswers = {};
    state.analysisSource = state.image ? 'photo' : 'text';
    $('dish-name').value = state.dishCandidates[0]?.name || '';
    $('analysis-note').textContent = [result.note, result.uncertain_items?.length ? `Uncertain: ${result.uncertain_items.join(', ')}. Please check these items.` : ''].filter(Boolean).join(' ');
    updateConfirmation(); setStep(2);
  } catch (error) { showError(error); }
  finally { button.disabled = false; button.firstChild.textContent = 'Analyze and continue '; checkModel(); }
}

function splitList(text) { return text.split(/[,;\n，、；]+/).map((item) => item.trim()).filter(Boolean); }

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function recipePhoto(recipe, localOnly = false) {
  if (recipe.source_name === 'UniTools' && recipe.photo_url && !localOnly) return { url:recipe.photo_url, kind:'catalog', label:'Recipe photo', alt:`Finished ${recipe.title}` };
  return { kind:'generated', label:'AI-generated serving illustration', alt:`AI-generated illustration of ${recipe.title}` };
}
const illustrationJobs = new Map();
const recipeMediaNodes = new Set();
new MutationObserver(() => {
  for (const media of recipeMediaNodes) {
    if (media.node.isConnected) media.connected = true;
    else { media.dispose(); recipeMediaNodes.delete(media); }
  }
}).observe(document.body, {childList:true,subtree:true});

function illustrationFor(recipe) {
  // Availability and other mutable UI metadata do not change the frozen recipe.
  const specKey = JSON.stringify([recipe.title,recipe.cuisine,recipe.ingredients.map(x => [x.name,x.amount]),recipe.steps,recipe.servings,recipe.method,recipe.image_prompt]);
  const cacheKey = recipe.illustration_key || specKey;
  let job = illustrationJobs.get(cacheKey) || illustrationJobs.get(specKey);
  if (!job) {
    const saved = recipe.image?.status === 'ready' && recipe.image.url ? recipe.image : null;
    job = {key:null,recipes:new Set(),listeners:new Set(),current:saved,lastReady:saved,running:false,version:0,wake:null};
    const publish = current => {
      job.current = current;
      if (current.status === 'ready' && current.url) job.lastReady = current;
      for (const item of job.recipes) {
        item.illustration_key = job.key || item.illustration_key;
        item.image = {key:job.key || item.illustration_key,...(current.status === 'ready' ? current : job.lastReady || current)};
      }
      persist();
      for (const listener of job.listeners) listener(current);
    };
    const wait = ms => new Promise(resolve => {
      const timer = setTimeout(() => { job.wake = null; resolve(); },ms);
      job.wake = () => { clearTimeout(timer); job.wake = null; resolve(); };
    });
    job.start = async () => {
      if (job.running || !job.listeners.size) return;
      job.running = true;
      const version = job.version;
      const active = () => version === job.version && job.listeners.size > 0;
      let failures = 0;
      try {
        while (active()) {
          try {
            if (!job.key) {
              const prepared = await api('/api/recipe-images/prepare', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(recipe)});
              if (!active()) return;
              job.key = prepared.key;
              illustrationJobs.set(job.key,job);
              publish(prepared);
            }
            let current = await api(`/api/recipe-images/${job.key}/status`);
            if (!active()) return;
            if (!(current.status === 'ready' && current.url) && !['queued','running','checking','describing'].includes(current.status)) {
              // Recover old withheld/failed jobs as well as new recipes automatically.
              publish({status:'queued'});
              current = await api(`/api/recipe-images/${job.key}/generate`, {method:'POST'});
              if (!active()) return;
            }
            publish(current);
            failures = 0;
            if (current.status === 'ready' && current.url && !current.updating) return;
            await wait(current.status === 'withheld' || current.status === 'failed' ? 4000 : 2000);
          } catch (error) {
            if (!active()) return;
            if (error.status === 404) job.key = null;
            publish({status:'reconnecting',detail:error.message});
            await wait(Math.min(15000,1000 * 2 ** Math.min(failures++,4)));
          }
        }
      } finally {
        // A removed media node can be replaced while its old request is finishing.
        job.running = false;
        if (version !== job.version && job.listeners.size) job.start();
      }
    };
    job.subscribe = listener => {
      job.listeners.add(listener);
      if (job.current) listener(job.current);
      job.start();
      return () => {
        job.listeners.delete(listener);
        if (!job.listeners.size) { job.version++; job.wake?.(); }
      };
    };
    illustrationJobs.set(specKey,job);
    illustrationJobs.set(cacheKey,job);
  }
  job.recipes.add(recipe);
  return job;
}
function recipeMedia(recipe, compact = false, onKind = () => {}) {
  const box = element('div', compact ? 'recipe-option-media' : 'recipe-photo');
  const loading = element('div', 'recipe-image-loading');
  loading.append(element('span','image-spinner','✳'),element('span','',compact ? 'Creating dish photo…' : 'Preparing your serving illustration…'));
  box.append(loading);
  const img = element('img',compact ? 'recipe-option-image' : 'recipe-photo-image'); img.hidden = true;
  box.append(img);
  const badge = compact ? null : element('span','recipe-photo-badge','AI illustration');
  if (badge) { badge.hidden = true; box.append(badge); }
  loading.setAttribute('role','status');
  let disposed = false, desiredUrl = '', loadedUrl = '', loadVersion = 0, retryTimer = null, candidate = null, unsubscribe = null, job = null;
  const message = reconnecting => {
    if (!img.hidden) return; // Keep the first illustration visible during an upgrade.
    loading.hidden = false;
    loading.lastElementChild.textContent = reconnecting ? 'Reconnecting to your illustration…' : compact ? 'Creating dish photo…' : 'Creating your serving illustration…';
  };
  const display = (url,kind,info = {},onFailure = null) => {
    if (disposed || !url || desiredUrl === url) return;
    desiredUrl = url;
    const version = ++loadVersion;
    clearTimeout(retryTimer);
    let failures = 0;
    const load = () => {
      if (disposed || version !== loadVersion) return;
      candidate = new Image();
      candidate.onload = () => {
        if (disposed || version !== loadVersion) return;
        img.src = candidate.src;
        img.alt = kind === 'catalog' ? `Finished ${recipe.title}` : `AI-generated illustration of ${recipe.title}`;
        loadedUrl = url;
        loading.hidden = true; img.hidden = false;
        if (badge) { badge.hidden = false; badge.textContent = kind === 'catalog' ? 'Recipe photo' : 'AI illustration'; }
        onKind(kind,info);
      };
      candidate.onerror = () => {
        if (disposed || version !== loadVersion) return;
        if (onFailure) { desiredUrl = loadedUrl; onFailure(); return; }
        message(true);
        if (++failures % 3 === 0) job?.start();
        retryTimer = setTimeout(load,Math.min(15000,1000 * 2 ** Math.min(failures - 1,4)));
      };
      candidate.src = failures ? `${url}${url.includes('?') ? '&' : '?'}load_retry=${failures}` : url;
    };
    load();
  };
  const generate = () => {
    if (disposed || unsubscribe) return;
    job = illustrationFor(recipe);
    unsubscribe = job.subscribe(image => {
      if (disposed) return;
      if (image.status === 'ready' && image.url) display(image.url,'generated',image);
      else message(image.status === 'reconnecting');
    });
  };
  const media = {node:box,connected:false,dispose:() => {
    disposed = true; loadVersion++; clearTimeout(retryTimer); unsubscribe?.();
    if (candidate) { candidate.onload = null; candidate.onerror = null; }
  }};
  recipeMediaNodes.add(media);
  const photo = recipePhoto(recipe);
  if (photo.kind === 'catalog') display(photo.url,'catalog',{},generate);
  else generate();
  return box;
}

function updateRecipeProgress(percent, title, tip) {
  $('recipe-progress-fill').style.width = `${percent}%`;
  $('recipe-progress-percent').textContent = `${percent}%`;
  $('recipe-progress-bar').setAttribute('aria-valuenow', String(percent));
  $('recipe-progress-title').textContent = title;
  $('recipe-progress-tip').textContent = tip;
}

function startRecipeProgress() {
  if (recipeProgressTimer) clearInterval(recipeProgressTimer);
  $('recipe-progress').hidden = false;
  $('step-2').classList.add('is-generating');
  for (const card of $('step-2').querySelectorAll('.section-card')) card.inert = true;
  $('cancel-task').disabled = false;
  const started = performance.now();
  const stages = [
    ['Reviewing your ingredients…', 'Finding dishes that use what you already have.'],
    ['Searching the recipe library…', 'Checking ingredients, time, and dietary preferences.'],
    ['Calculating each dish…', 'Adding serving sizes and estimated calories.'],
    ['Putting on the finishing touches…', 'Your cooking plan is coming together.'],
  ];
  const tick = () => {
    const elapsed = performance.now() - started;
    const percent = Math.min(92, 5 + Math.round(87 * (1 - Math.exp(-elapsed / 28000))));
    const stage = percent < 28 ? 0 : percent < 55 ? 1 : percent < 78 ? 2 : 3;
    updateRecipeProgress(percent, ...stages[stage]);
  };
  tick();
  recipeProgressTimer = setInterval(tick, 250);
}

function stopRecipeProgress() {
  if (recipeProgressTimer) clearInterval(recipeProgressTimer);
  recipeProgressTimer = null;
  $('recipe-progress').hidden = true;
  $('step-2').classList.remove('is-generating');
  for (const card of $('step-2').querySelectorAll('.section-card')) card.inert = false;
  $('recommend-button').disabled = !!state.clarification.length;
}

function renderRecipePicker() {
  const picker = $('recipe-picker');
  picker.replaceChildren();
  for (const [index, recipe] of state.recipes.entries()) {
    const photo = recipePhoto(recipe);
    const button = element('button', 'recipe-option');
    button.type = 'button';
    button.setAttribute('aria-label', `Show recipe ${index + 1}: ${recipe.title}`);
    button.setAttribute('aria-controls', 'recipe-list');
    const image = recipeMedia(recipe,true);
    const text = element('span', 'recipe-option-text');
    text.append(element('small', '', `RECIPE ${String(index + 1).padStart(2, '0')} · ${recipe.minutes} MIN`), element('strong', '', recipe.title));
    const origin = recipe.source_name === 'UniTools' ? 'UniTools' : recipe.source_name === 'Cook Tonight Kitchen' ? 'Kitchen recipe' : 'Qwen idea';
    text.append(element('span', 'recipe-option-origin', [recipe.cuisine, origin].filter(Boolean).join(' · ')));
    if (recipe.calories_per_serving != null) text.append(element('span', 'recipe-option-kcal', `≈ ${recipe.calories_per_serving} kcal / serving`));
    const needed = recipe.to_prepare || [];
    text.append(element('span', needed.length ? 'recipe-option-need' : 'recipe-option-ready',
      needed.length ? `Need ${needed.length} more main ingredient${needed.length === 1 ? '' : 's'}` : 'Main ingredients ready'));
    button.append(image, text);
    button.addEventListener('click', () => selectRecipe(index));
    picker.append(button);
  }
}

function selectRecipe(index) {
  stopTimer();
  state.activeRecipe = index;
  for (const [position, button] of [...$('recipe-picker').children].entries()) {
    const selected = position === index;
    button.classList.toggle('selected', selected);
    button.setAttribute('aria-pressed', String(selected));
  }
  $('recipe-list').replaceChildren(renderRecipe(state.recipes[index], index));
  const recipe = state.recipes[index];
  const used = recipe.available || [];
  const unused = state.ingredients.filter(name => !used.some(item => canonicalIngredient(item) === canonicalIngredient(name)));
  $('result-subtitle').textContent = `${recipe.cuisine ? `${recipe.cuisine} · ` : ''}${used.length ? `Uses your ${used.join(', ')}.` : 'Check the ingredients needed for this dish.'}${unused.length ? ` Not used in this recipe: ${unused.join(', ')} (your dietary preferences and the dish determine what is used).` : ''}`;
  $('favorite-recipe').textContent = isFavorite(recipe) ? '♥ Saved recipe' : '♡ Save recipe';
  $('replace-from').replaceChildren(...recipe.ingredients.filter(x => !(recipe.assumed_staples || []).includes(x.name)).map(x => { const option = element('option', '', x.name); option.value = x.name; return option; }));
  $('cooking-mode').hidden = true;
  persist();
}

function renderRecipe(recipe, index) {
  const card = element('article', 'recipe-card');
  const photo = recipePhoto(recipe);
  let photoNotice;
  let actualKind = photo.kind;
  card.append(recipeMedia(recipe,false, (kind, info) => {
    actualKind = kind;
    if (photoNotice) photoNotice.textContent = kind === 'catalog' ? `Photo: ${recipe.photo_author} · ${recipe.photo_license}.` : 'AI-generated serving illustration. Appearance can vary; follow the listed ingredients and cooking steps.';
  }));
  const header = element('div', 'recipe-card-header');
  header.append(element('div', 'recipe-kicker', `RECIPE ${String(index + 1).padStart(2, '0')} · ${[recipe.cuisine, recipe.source_name || 'COOK TONIGHT'].filter(Boolean).join(' · ')}`));
  header.append(element('h3', '', recipe.title));
  header.append(element('p', '', recipe.description));
  const meta = element('div', 'meta');
  meta.append(element('span', '', `◷ ${recipe.minutes} min`), element('span', '', `♧ ${recipe.servings} servings`));
  if (recipe.calories_per_serving != null) meta.append(element('span', '', `≈ ${recipe.calories_per_serving} kcal / serving`));
  header.append(meta); card.append(header);
  const body = element('div', 'recipe-card-body');
  const missing = recipe.to_prepare || [];
  body.append(element('p', missing.length ? 'shopping-callout' : 'ready-callout', missing.length
    ? `This recipe needs ${missing.length} additional main ingredient${missing.length === 1 ? '' : 's'}. See “To buy” below.`
    : 'You have the main ingredients for this recipe.'));
  body.append(ingredientTable(recipe));
  if (recipe.calories_total != null && recipe.calories_per_serving != null) {
    const energy = element('section', 'calorie-panel');
    energy.setAttribute('aria-label', 'Estimated calories');
    const heading = element('div', 'calorie-panel-heading');
    heading.append(element('span', 'calorie-icon', '◉'), element('div', 'calorie-label', 'ESTIMATED ENERGY'));
    energy.append(heading);
    const values = element('div', 'calorie-values');
    const perServing = element('div', 'calorie-value');
    perServing.append(element('strong', '', `${recipe.calories_per_serving} kcal`), element('span', '', 'per serving'));
    const total = element('div', 'calorie-value');
    total.append(element('strong', '', `${recipe.calories_total} kcal`), element('span', '', 'whole recipe'));
    values.append(perServing, total);
    energy.append(values);
    const formula = recipe.source_name === 'UniTools'
      ? `${recipe.calories_per_serving} kcal × ${recipe.servings} servings = ${recipe.calories_total} kcal total`
      : `${recipe.calories_total} kcal ÷ ${recipe.servings} servings ≈ ${recipe.calories_per_serving} kcal each`;
    energy.append(element('p', 'calorie-formula', formula));
    energy.append(element('p', 'calorie-basis', recipe.calorie_basis || 'Approximate value; actual calories vary by ingredients and cooking method.'));
    if (recipe.calorie_components?.length) {
      const details = element('details', 'calorie-details');
      details.append(element('summary', '', 'See ingredient estimates'));
      const breakdown = element('ul', 'calorie-breakdown');
      for (const item of recipe.calorie_components) breakdown.append(element('li', '', `${item.name} · ${Math.round(item.kcal)} kcal`));
      details.append(breakdown); energy.append(details);
    }
    body.append(energy);
  }
  if (recipe.equipment?.length) body.append(element('p', 'pantry-note', `Equipment: ${recipe.equipment.join(', ')}.`));
  if (recipe.match_reason) body.append(element('p', 'fine-print', recipe.match_reason));
  body.append(element('h4', '', 'How to make it'));
  const steps = element('ol', 'steps-list');
  for (const step of recipe.steps) steps.append(element('li', '', step));
  body.append(steps);
  if (recipe.tips) body.append(element('p', 'tip', `Tip · ${recipe.tips}`));
  photoNotice = element('p','photo-disclaimer',actualKind === 'catalog' ? `Photo: ${recipe.photo_author} · ${recipe.photo_license}.` : 'AI-generated serving illustration. Appearance can vary; follow the listed ingredients and cooking steps.');
  body.append(photoNotice);
  if (recipe.source_url) {
    const source = element('p', 'source-credit');
    source.append('Recipe data: ');
    const link = element('a', '', recipe.source_name);
    link.href = recipe.source_url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    source.append(link, ` · ${recipe.source_license}`);
    body.append(source);
  }
  card.append(body);
  return card;
}

function ingredientTable(recipe) {
  const section = element('section', 'recipe-ingredients');
  section.setAttribute('aria-label', 'Ingredients and required quantities');
  section.append(element('h4', '', `Ingredients · ${recipe.servings} serving${recipe.servings === 1 ? '' : 's'}`));
  const table = element('table', 'ingredient-table');
  const head = element('thead');
  const headings = element('tr');
  for (const label of ['Ingredient','Amount','Status']) {
    const cell = element('th', '', label); cell.scope = 'col'; headings.append(cell);
  }
  head.append(headings);
  const rows = element('tbody');
  for (const ingredient of recipe.ingredients) {
    const availability = ingredient.availability || ((recipe.available || []).includes(ingredient.name)
      ? 'available' : (recipe.assumed_staples || []).includes(ingredient.name) ? 'pantry' : 'needed');
    const row = element('tr');
    row.append(element('td', 'ingredient-name', ingredient.name), element('td', 'ingredient-amount', ingredient.amount));
    const status = element('td');
    status.append(element('span', `ingredient-status ${availability}`,
      {available:'You have',pantry:'Pantry · check',needed:'To buy'}[availability]));
    row.append(status); rows.append(row);
  }
  table.append(head,rows); section.append(table);
  section.append(element('p', 'fine-print', 'Amounts are for the whole recipe. Check your pantry basics and that you have enough for every serving.'));
  return section;
}

function canonicalIngredient(value) {
  return value.toLowerCase().replace(/\b(?:ripe|fresh|whole|large|medium|small)\s+/g, '').replace(/tomatoes/g, 'tomato').replace(/potatoes/g, 'potato').replace(/eggs/g, 'egg').trim();
}

function fieldError(id, message) {
  const field = $(id);
  let note = $(`${id}-error`);
  if (!note) { note = element('span','field-error'); note.id = `${id}-error`; note.setAttribute('role','alert'); field.after(note); field.setAttribute('aria-describedby',note.id); }
  note.hidden = !message; note.textContent = message; field.setAttribute('aria-invalid',String(!!message));
}
function validateIntegerField(id, min, max, message) {
  const field = $(id);
  const value = Number(field.value);
  const valid = field.value.trim() !== '' && Number.isInteger(value) && value >= min && value <= max;
  fieldError(id,valid ? '' : message);
  return valid;
}
function validateServings() {
  const field = $('servings');
  const value = field.valueAsNumber;
  const valid = field.value !== '' && Number.isInteger(value) && value >= 1 && value <= 12;
  $('servings-error').hidden = valid;
  $('servings-error').textContent = valid ? '' : 'Enter a whole number from 1 to 12.';
  field.setAttribute('aria-invalid', String(!valid));
  if (!valid) field.focus();
  return valid;
}

function validatePreferences() {
  const checks = [validateServings(),
    validateIntegerField('max-minutes',10,240,'Choose a cooking time from 10 to 240 minutes.'),
    validateIntegerField('max-extra',0,5,'Choose 0 to 5 additional main ingredients.')];
  const tasteValid = $('taste').value.length <= 80;
  fieldError('taste',tasteValid ? '' : 'Keep taste preferences within 80 characters.');
  const valid = checks.every(Boolean) && tasteValid;
  if (!valid) document.querySelector('[aria-invalid="true"]')?.focus();
  return valid;
}

function buildPayload() {
  return {
    mode: state.mode, dish_name: $('dish-name').value.trim(), ingredients: [...state.ingredients],
    preferences: {
      servings: Number($('servings').value), max_minutes: Number($('max-minutes').value), diet: $('diet').value,
      allergies: splitList($('allergies').value), excluded: splitList($('excluded').value),
      cuisine: chosenCuisine() || '', taste: $('taste').value.trim(), max_extra_ingredients: Number($('max-extra').value),
      equipment: [...document.querySelectorAll('#equipment-choices input:checked')].map(x => x.value),
    }
  };
}

async function recommend() {
  if (!validatePreferences()) return;
  if (state.clarification.length) return showMessage('Please confirm the specific ingredients first.');
  if (state.mode === 'dish' && !$('dish-name').value.trim()) return showMessage('Please confirm a dish name.');
  if (state.mode === 'pantry' && !state.ingredients.length) return showMessage('Please add at least one ingredient.');
  const cuisine = chosenCuisine();
  if (cuisine === null) return showMessage('Please choose a cuisine, or select Explore worldwide.');
  if (document.querySelector('.cuisine-choice.selected')?.dataset.cuisine === 'other' && !cuisine) return showMessage('Please enter a country or food tradition.');
  if (state.pending) {
    const cancelled = await cancelGeneration();
    if (!cancelled) return;
  }
  state.pending = { key: crypto.randomUUID(), payload: buildPayload(), id: null };
  persist();
  await resumeTask();
}

function showResults(result, record = true) {
  state.recipes = result.recipes;
  state.warnings = result.warnings || [];
  $('result-notice').hidden = !state.warnings.length;
  $('result-notice').textContent = state.warnings.join(' ');
  renderRecipePicker(); selectRecipe(Math.min(state.activeRecipe || 0, state.recipes.length - 1));
  if (record) {
    notebook.recent.unshift({ date: new Date().toISOString(), recipes: state.recipes, ingredients: [...state.ingredients], mode: state.mode, preferences: preferencesSnapshot() });
    notebook.recent = notebook.recent.slice(0, 8);
  }
  setStep(3); renderNotebook(); persist();
}

async function resumeTask() {
  if (!state.pending) return;
  const version = ++generationVersion;
  const pending = state.pending;
  const button = $('recommend-button');
  button.disabled = true; button.firstChild.textContent = 'Finding your recipes… ';
  showMessage(''); startRecipeProgress();
  let consecutiveFailures = 0;
  try {
    while (version === generationVersion) {
      let job;
      try {
        job = pending.id ? await api(`/api/tasks/${pending.id}`)
          : await api('/api/tasks', { method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': pending.key }, body: JSON.stringify(pending.payload) });
        if (version !== generationVersion) return;
        consecutiveFailures = 0;
      } catch (error) {
        if (version !== generationVersion) return;
        if (error.status) throw error;
        $('task-status').textContent = 'Connection interrupted. Your task is saved; reconnecting…';
        if (++consecutiveFailures >= 5) throw error;
        await new Promise(resolve => setTimeout(resolve, 2000));
        continue;
      }
      pending.id = job.id; persist();
      $('task-status').textContent = `${job.stage} · Request ${job.id.slice(0, 8)}`;
      if (job.status === 'succeeded') {
        if (!job.result?.recipes?.length) throw new Error('The task returned no recipes. Adjust your ingredients and try again.');
        state.pending = null;
        state.activeRecipe = 0;
        showResults(job.result);
        return;
      }
      if (job.status === 'failed') {
        state.pending = null; persist();
        throw Object.assign(new Error(job.error.detail), { status: job.error.status, requestID: job.request_id });
      }
      if (job.status === 'cancelled') { state.pending = null; persist(); return; }
      await new Promise(resolve => setTimeout(resolve, 1500));
    }
  } catch (error) {
    if (version === generationVersion) {
      if (error.status === 422 && error.fields && !pending.id) { state.pending = null; persist(); }
      showError(error);
    }
  } finally {
    if (version === generationVersion) {
      stopRecipeProgress(); button.disabled = !!state.clarification.length; button.firstChild.textContent = 'Find recipes '; checkModel(); persist();
    }
  }
}

async function cancelGeneration() {
  if (!state.pending) return true;
  const pending = state.pending;
  $('cancel-task').disabled = true;
  ++generationVersion;
  try {
    // Repeating the create request retrieves the same job if the first response was lost.
    const job = pending.id ? pending : await api('/api/tasks', { method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': pending.key }, body: JSON.stringify(pending.payload) });
    await api(`/api/tasks/${job.id}`, { method: 'DELETE' });
    state.pending = null; persist(); stopRecipeProgress();
    $('recommend-button').disabled = !!state.clarification.length;
    $('recommend-button').firstChild.textContent = 'Find recipes ';
    showMessage('Recipe generation cancelled. You can edit your ingredients and preferences.');
    return true;
  } catch (error) { stopRecipeProgress(); showError(error); return false; }
}

async function startOver() {
  if (state.pending && !await cancelGeneration()) return;
  stopTimer();
  state.clarification = []; state.clarificationAnswers = {}; state.clarificationQuestions = []; state.warnings = [];
  $('dish-input').value = ''; $('dish-name').value = ''; $('analysis-note').textContent = '';
  if (state.imageUrl) URL.revokeObjectURL(state.imageUrl);
  state.image = null; state.imageUrl = null; state.ingredients = []; state.dishCandidates = []; state.recipes = []; state.activeRecipe = 0;
  $('image-input').value = ''; $('ingredient-text').value = ''; $('drop-empty').hidden = false; $('drop-preview').hidden = true;
  $('custom-cuisine').value = '';
  for (const button of document.querySelectorAll('.cuisine-choice')) { button.classList.remove('selected'); button.setAttribute('aria-pressed', 'false'); }
  $('custom-cuisine-wrap').hidden = true;
  $('recipe-picker').replaceChildren(); $('recipe-list').replaceChildren(); setStep(1);
}

for (const button of document.querySelectorAll('.mode-option')) button.addEventListener('click', () => setMode(button.dataset.mode));
for (const button of document.querySelectorAll('.cuisine-choice')) { button.setAttribute('aria-pressed', 'false'); button.addEventListener('click', () => selectCuisine(button.dataset.cuisine)); }
$('image-input').addEventListener('change', (event) => setImage(event.target.files[0]));
const dropzone = $('dropzone');
dropzone.addEventListener('dragover', (event) => { event.preventDefault(); dropzone.classList.add('dragover'); });
dropzone.addEventListener('dragleave', () => dropzone.classList.remove('dragover'));
dropzone.addEventListener('drop', (event) => { event.preventDefault(); dropzone.classList.remove('dragover'); setImage(event.dataTransfer.files[0]); });
$('analyze-button').addEventListener('click', analyze);
$('add-ingredient').addEventListener('click', () => { addIngredient($('new-ingredient').value); $('new-ingredient').value = ''; });
$('new-ingredient').addEventListener('keydown', (event) => { if (event.key === 'Enter') { event.preventDefault(); $('add-ingredient').click(); } });
$('recommend-button').addEventListener('click', recommend);
$('start-over').addEventListener('click', startOver);
for (const button of document.querySelectorAll('[data-back]')) button.addEventListener('click', async () => {
  if (state.pending && !await cancelGeneration()) return;
  stopTimer(); setStep(Number(button.dataset.back));
});
$('cancel-task').addEventListener('click', cancelGeneration);
for (const id of ['servings','max-minutes','max-extra','taste']) $(id).addEventListener('input', () => fieldError(id,''));
$('clarification-confirm').addEventListener('click', () => {
  const missing = state.clarification.find(raw => !state.clarificationAnswers[raw]?.skipped && !state.clarificationAnswers[raw]?.selected.length);
  if (missing) return showMessage(`Please specify “${missing}”, or mark that you do not have it.`);
  const chosen = state.clarification.flatMap(raw => state.clarificationAnswers[raw]?.selected || []);
  if (state.mode === 'pantry' && !state.ingredients.length && !chosen.length) return showMessage('Add at least one specific ingredient, or go back and upload a photo.');
  for (const name of chosen) addIngredient(name);
  state.clarification = []; state.clarificationAnswers = {}; state.clarificationQuestions = [];
  renderClarification(); persist(); showMessage('Ingredients confirmed. Choose your cooking preferences to continue.');
});
$('dish-name').addEventListener('input', updateCuisineContext);
for (const input of document.querySelectorAll('input, textarea, select')) input.addEventListener('change', persist);


function recipeKey(recipe) {
  return `${recipe.title}|${recipe.source_id || ''}|${recipe.ingredients.map(x => x.name + ':' + x.amount).join('|')}`;
}
function isFavorite(recipe) { return notebook.favorites.some(x => recipeKey(x.recipe) === recipeKey(recipe)); }
function renderNotebook() {
  const box = $('saved-items'); box.replaceChildren();
  $('saved-kitchen').hidden = !notebook.recent.length && !notebook.favorites.length;
  const addEntry = (label, callback) => {
    const button = element('button', 'notebook-entry', label); button.type = 'button';
    button.addEventListener('click', async () => {
      if (state.pending && !await cancelGeneration()) return;
      stopTimer(); callback();
    }); box.append(button);
  };
  for (const item of notebook.favorites) addEntry(`♥ ${item.recipe.title}`, () => {
    state.mode = item.mode; state.ingredients = [...item.ingredients]; setMode(state.mode);
    applyPreferences(item.preferences); showResults({ recipes: [item.recipe] }, false);
  });
  for (const item of notebook.recent) addEntry(`${new Date(item.date).toLocaleDateString('en-US', { month: 'short', day: 'numeric' })} · ${item.recipes[0]?.title} · ${item.recipes.length} choices`, () => {
    state.mode = item.mode; state.ingredients = [...item.ingredients]; setMode(state.mode);
    applyPreferences(item.preferences); state.activeRecipe = 0; showResults({ recipes: item.recipes }, false);
  });
}
$('favorite-recipe').addEventListener('click', () => {
  const recipe = state.recipes[state.activeRecipe];
  if (isFavorite(recipe)) notebook.favorites = notebook.favorites.filter(x => recipeKey(x.recipe) !== recipeKey(recipe));
  else notebook.favorites.unshift({ recipe, mode: state.mode, ingredients: [...state.ingredients], preferences: preferencesSnapshot() });
  notebook.favorites = notebook.favorites.slice(0, 30);
  $('favorite-recipe').textContent = isFavorite(recipe) ? '♥ Saved recipe' : '♡ Save recipe';
  renderNotebook(); persist();
});
$('clear-notebook').addEventListener('click', () => { notebook = { recent: [], favorites: [] }; renderNotebook(); persist(); });
$('copy-shopping').addEventListener('click', async () => {
  const recipe = state.recipes[state.activeRecipe];
  const items = recipe.ingredients.filter(x => (recipe.to_prepare || []).includes(x.name));
  const text = `${recipe.title}\nShopping list\n${items.length ? items.map(x => `${x.name}: ${x.amount}`).join('\n') : 'Main ingredients ready.'}\n\nPantry basics to check: ${(recipe.assumed_staples || []).join(', ') || 'none listed'}`;
  try { await navigator.clipboard.writeText(text); showMessage('Shopping list copied.'); }
  catch {
    showMessage('Copy your shopping list below:');
    const field = element('textarea', 'copy-list'); field.value = text; field.readOnly = true; $('message').append(field); field.select();
  }
});
$('replace-button').addEventListener('click', async () => {
  const oldName = $('replace-from').value;
  const replacement = $('replace-with').value.trim();
  if (!replacement) return showMessage('Enter the replacement ingredient you have.');
  if (canonicalIngredient(replacement) === canonicalIngredient(oldName)) return showMessage('Choose a different replacement ingredient.');
  state.ingredients = state.ingredients.filter(x => canonicalIngredient(x) !== canonicalIngredient(oldName));
  addIngredient(replacement);
  $('excluded').value = [...new Set([...splitList($('excluded').value), oldName])].join(', ');
  updateConfirmation(); setStep(2); await recommend();
});
function renderCookingStep() {
  const recipe = state.recipes[state.activeRecipe];
  $('cooking-counter').textContent = `STEP ${cookingStep + 1} OF ${recipe.steps.length} · ${recipe.title}`;
  $('cooking-instruction').textContent = recipe.steps[cookingStep];
  $('previous-step').disabled = cookingStep === 0;
  $('next-step').disabled = cookingStep === recipe.steps.length - 1;
}
$('cook-mode').addEventListener('click', () => { cookingStep = 0; $('cooking-mode').hidden = false; renderCookingStep(); $('cooking-mode').scrollIntoView({ behavior: 'smooth', block: 'center' }); });
$('previous-step').addEventListener('click', () => { cookingStep = Math.max(0, cookingStep - 1); renderCookingStep(); });
$('next-step').addEventListener('click', () => { cookingStep = Math.min(state.recipes[state.activeRecipe].steps.length - 1, cookingStep + 1); renderCookingStep(); });
$('close-cooking').addEventListener('click', () => { $('cooking-mode').hidden = true; stopTimer(); });
function stopTimer() {
  if (timerInterval) clearInterval(timerInterval);
  timerInterval = null; timerDeadline = null;
  $('timer-display').textContent = '';
}
$('timer-start').addEventListener('click', () => {
  const minutes = $('timer-minutes').valueAsNumber;
  if (!Number.isFinite(minutes) || minutes < .1 || minutes > 240) return showMessage('Enter a timer duration from 0.1 to 240 minutes.');
  stopTimer(); timerDeadline = Date.now() + minutes * 60000;
  const tick = () => {
    const seconds = Math.max(0, Math.ceil((timerDeadline - Date.now()) / 1000));
    $('timer-display').textContent = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
    if (!seconds) { clearInterval(timerInterval); timerInterval = null; $('timer-display').textContent = 'Timer finished — check your food.'; $('timer-display').setAttribute('role', 'alert'); }
  };
  $('timer-display').setAttribute('role', 'timer'); tick(); timerInterval = setInterval(tick, 250);
});
$('timer-stop').addEventListener('click', stopTimer);

function restore() {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null');
    if (!saved?.state) return;
    Object.assign(state, saved.state, { image: null, imageUrl: null });
    notebook = saved.notebook || { recent: [], favorites: [] };
    $('ingredient-text').value = saved.input || '';
    $('dish-input').value = saved.dishInput || '';
    $('dish-name').value = saved.dishName || state.dishCandidates[0]?.name || '';
    setMode(state.mode); applyPreferences(saved.preferences); updateConfirmation();
    renderNotebook();
    if (state.pending) { setStep(2); resumeTask(); }
    else if (state.step === 3 && state.recipes.length) showResults({ recipes: state.recipes, warnings: state.warnings }, false);
    else { setStep(state.step === 2 ? 2 : 1); if (state.analysisSource === 'photo') showMessage('Your confirmed ingredients were restored. Upload the photo again if you want to analyze it again.'); }
  } catch { /* Invalid or unavailable storage starts a fresh kitchen. */ }
}
window.addEventListener('online', () => { if (state.pending && !recipeProgressTimer) resumeTask(); });
restore();
checkModel();
