'use strict';
/* The live demo: made-up chats and agents in place of a real server. The page itself is the one you install. */
window.OFFICE_DEMO = (() => {
  const T0 = Date.now() / 1000, flag = name => (location.hash.slice(1).split('&').find(f => f.startsWith(name + '=')) || '').slice(name.length + 1);
  const ROOM = +flag('room') || 0, PAST = flag('past');
  addEventListener('hashchange', () => { if ((+flag('room') || 0) !== ROOM) location.reload(); });
  const CANT = 'This is a demo, so nobody can really read that. In your own office, your words go to the agent and its real answer appears here.';

  // from: seconds since the page opened (negative: already here). done: when it finishes.
  const BAKERY = [
    { name: 'Juniper', role: 'Menu page builder', seed: 101, from: -640, acts: [['write', 'Writing the menu page'], ['read', 'Reading the price list'], ['write', 'Adding the seasonal specials'], ['run', 'Checking the page on a phone screen']],
      brief: 'Build the menu page for the bakery website.\n\n- Use the prices in `menu.csv`. Do not change them.\n- Group items by bread, pastry and cake.\n- It must be readable on a phone.\n\nReport what you built and anything that looks wrong in the price list.',
      simple: 'I am making the page where people see what the bakery sells and what it costs.', left: 'Two things: the seasonal specials, and one last look on a small phone.',
      report: 'The menu page is ready: **42 items** in three groups, and it reads well on a phone.\n\n**Worth a look**\n- The almond croissant is listed twice, at two different prices. I used the higher one.' },
    { name: 'Pickle', role: 'Order form builder', seed: 219, from: -600, done: 75, acts: [['write', 'Writing the order form'], ['run', 'Running the form tests'], ['think', 'Thinking about pickup times'], ['write', 'Fixing the date picker']],
      brief: 'Build the form for ordering a cake.\n\n- Name, phone, cake, pickup day.\n- No pickup on Mondays: the bakery is closed.\n- Write tests for the pickup rules.',
      simple: 'I am making the form people fill in to order a cake. The tricky part is not letting them pick a Monday.', left: 'One test still fails: orders placed late on a Sunday.',
      report: 'The cake order form works, and **all 14 tests pass**. Nobody can choose a Monday or a day that has already passed.\n\n| Check | Result |\n|---|---|\n| Closed on Mondays | Works |\n| Late Sunday orders | Fixed |\n| Missing phone number | Asks for it |' },
    { name: 'Marlowe', role: 'Photo editor', seed: 333, from: -560, done: 32, acts: [['run', 'Shrinking 18 photos'], ['read', 'Looking at the storefront photos'], ['report', 'Writing the report']],
      brief: 'Make the bakery\'s 18 photos load fast without looking worse. Keep the originals.', simple: 'Big photos make a website slow. I am making them smaller without anyone noticing.', left: 'Three photos and a short report.',
      report: 'All 18 photos now load about **six times faster**, and I could not see a difference side by side. The originals are untouched.' },
    { name: 'Biscuit', role: 'Opening hours researcher', seed: 47, from: -500, quiet: true, acts: [['web', 'Searching for holiday opening hours']],
      brief: 'Find which public holidays the bakery should list as closed. Give a source for each.', simple: 'I am finding out which holidays the bakery should mark as closed.', left: 'I am writing up the list now.',
      report: 'There are **six holidays** to list as closed, each with a source.' },
    { name: 'Olive', role: 'Accessibility checker', seed: 58, from: -480, done: -60, acts: [['read', 'Reading the home page'], ['run', 'Going through the page with only a keyboard'], ['run', 'Listening with a screen reader'], ['read', 'Checking the text colors']],
      brief: 'Check that people who use a keyboard or a screen reader can use the home page. Fix nothing, only report.', simple: 'I checked whether everyone can use the site, including people who cannot see it or use a mouse.', left: 'Nothing. My report is above.',
      report: 'The home page works by keyboard, with **two small problems** to fix.\n\n**Problems**\n- The phone icon has no name, so a screen reader only says "button".\n- The pale pink text (`#f0b8c4`) is too light to read on white. A darker `#a8385a` works.\n\n**Fine**\n- Headings, links and the map' },
    { name: 'Waffles', role: 'Map and directions', seed: 64, from: -450, stopped: true, acts: [['write', 'Drawing the map']],
      brief: 'Add a small map with directions from the harbor parking lot.', simple: 'I was adding a map, until someone stopped me.', left: 'The walking directions. Send me a message and I will carry on.',
      report: 'The map is in, with walking directions from the harbor parking lot.' },
    { name: 'Clementine', role: 'Independent tester', seed: 712, from: 9, acts: [['read', 'Reading the order form'], ['run', 'Ordering 30 pretend cakes'], ['think', 'Thinking of ways to break the form'], ['run', 'Trying a phone number with letters']],
      brief: 'Try to break the order form the way a hurried customer would. Do not read how it was built first.', simple: 'I pretend to be a customer in a hurry and try to break things.', left: 'Trying it with a very slow connection.',
      report: 'I ordered **30 pretend cakes** and could not break the form.' },
  ];
  const crew = (names, act) => names.map(([name, role, seed, done], i) => ({ name, role, seed, from: -900 + i * 40, done, acts: [act], brief: 'You are a made-up agent in a demo. Your job title says it all.', simple: 'My job title says it all.', left: 'Not much.', report: 'All done, without surprises.' }));
  // What was sent in the chat. The pictures are drawn by the office itself (sketch), from their key.
  const sent = (key, name, kind, size) => ({ key, name, kind, size, v: 1, path: 'C:\\Projects\\harbor-street-bakery\\' + name });
  const ROOMS = [
    { title: 'Harbor Street Bakery website', project: 'harbor-street-bakery', act: ['read', 'Reviewing the menu page'], agents: BAKERY, say: [['me', 'Build a small website for a bakery: menu, cake orders, opening hours and a map. Something like this picture, with these prices.', [sent('12', 'website idea.png', 'image', 88000), sent('90', 'price list.xlsx', 'file', 24000)]], ['them', 'On it. I split the work between **six agents**, so the pages, photos and checks happen at the same time. You can click any of them to see how it is going.'], ['them', 'A first look at the home page and the menu page.', [sent('19', 'home page.png', 'image', 91000), sent('26', 'menu page.png', 'image', 94000)]]] },
    { title: 'Which board game wins most often?', project: 'board-game-study', act: ['run', 'Running 10,000 games'], agents: crew([['Maple', 'Game simulator', 905], ['Gizmo', 'Statistics checker', 418], ['Nutmeg', 'Chart maker', 277, -30]], ['run', 'Playing game 4,120 of 10,000']), say: [['me', 'Does going first really help? Measure it.'], ['them', 'I will play thousands of games and count. Three agents are on it.']] },
    { title: 'Tidy up my photo library', project: 'photos', act: null, agents: [], say: [['me', 'Find the duplicate photos. Do not delete anything.'], ['them', 'I found **212 duplicates** and listed them. Nothing was deleted.']] },
    { title: 'Space game: moon level', project: 'moon-hopper', act: ['write', 'Writing the low-gravity jump'], agents: crew([['Rocket', 'Moon surface artist', 611], ['Pepper', 'Sound designer', 86], ['Domino', 'Level tester', 540], ['Mochi', 'Bug fixer', 23, -10]], ['write', 'Working on the moon level']), say: [['me', 'Add a level on the moon.'], ['them', 'Four agents are building it: the surface, the sounds, the jumping and the testing.']] },
  ];
  const DAY = 86400, EARLIER = [
    ['Recipe scaler app', 'recipe-scaler', 1.1, crew([['Fig', 'Unit converter', 151, -1], ['Clover', 'Interface builder', 388, -1], ['Bean', 'Independent tester', 734, -1]], ['run', 'Testing']), 'Scaling from 4 to 6 people now rounds eggs sensibly.'],
    ['Plan a week in Lisbon', 'travel', 3.2, crew([['Taco', 'Train timetable researcher', 262, -1], ['Pippin', 'Museum researcher', 97, -1]], ['web', 'Searching']), 'Most museums are closed on Mondays, so the plan starts with the coast.'],
    ['Birdsong quiz', 'birdsong-quiz', 6.4, crew([['Wren', 'Sound finder', 45, -1], ['Moss', 'Quiz builder', 829, -1], ['Cosmo', 'Picture finder', 300, -1], ['Poppy', 'Fact checker', 512, -1]], ['web', 'Searching']), 'All 40 bird calls have a credited, freely licensed recording.'],
    ['Old laptop cleanup', 'laptop', 41, crew([['Otis', 'Large file finder', 667, -1]], ['read', 'Reading']), 'Three old backups take up most of the space.', true],
  ];

  const room = ROOMS[ROOM] || ROOMS[0], asks = [], hired = [], change = {};
  const NEW = ['Peanut', 'Saffron', 'Tofu', 'Hazel', 'Noodle', 'Ziggy', 'Bramble', 'Kiwi'];
  const idOf = (r, i) => 'a' + r + '-' + i, all = () => [...room.agents.map((a, i) => ({ ...a, id: idOf(ROOM, i) })), ...hired];
  const live = (a, id, t, now) => { // one agent as the page expects it
    const c = change[id] || {}, ended = c.done || (a.done !== undefined && t > a.done && !c.again) || false;
    const status = c.stopped || a.stopped && !c.again ? 'stopped' : ended ? 'done' : a.quiet && !c.again ? 'quiet' : 'working';
    const k = Math.max(0, Math.floor((t - a.from) / 7)), [kind, text] = a.acts[k % a.acts.length];
    const mine = asks.filter(r => r.agent === id), m = mine.filter(r => r.action === 'message').pop(), age = m ? now - m.at : 0;
    return { id, name: a.name, role: c.role || a.role, status, seed: a.seed, type: 'general-purpose', model: c.model || a.model || 'opus', effort: c.effort || a.effort || 'medium', fired: !!c.fired, started: T0 + a.from, last: status === 'quiet' ? T0 - 95 : status === 'working' ? now - 2 : ended && a.done !== undefined ? T0 + Math.min(a.done, t) : Math.max(T0 - 50, T0 + a.from),
      leaving: mine.some(r => r.action === 'fire' && r.status !== 'done'), steps: status === 'working' ? k + 3 : Math.min(k, 60) + 3, activity: { kind, text },
      ...(m && { mail: age < 3 ? 'queued' : age < 5 ? 'passing' : age < 9 ? 'thinking' : null, reply: age < 9 ? null : { t: m.at + 9, text: m.answer } }) };
  };
  let set = { all: {}, here: {} }; try { set = { ...set, ...JSON.parse(localStorage.officePrefs) }; } catch {} // the page keeps a copy of the settings, so the demo remembers them too
  // The Codex job lives in both pages of the demo (wing.js), so they share when it started.
  try { sessionStorage.demoCodex ||= T0 - 75; } catch {}
  const codex = now => { let from = T0 - 75; try { from = +sessionStorage.demoCodex; } catch {} return ROOM || PAST ? null : { jobs: 1, running: now - from < 170 ? ['Second opinion on the order form'] : [] }; };
  const answerFor = (a, text) => /simpl/i.test(text) ? a.simple : /left/i.test(text) ? a.left : /wrap/i.test(text) ? 'Wrapping up now. My report is ready.' : CANT;
  const leadSays = text => !ROOM && /codex|second opinion/i.test(text) ? 'On it. Codex is looking at the order form now. **Click its desk**, the first cubicle, to watch.' : /going/i.test(text) ? 'Going well. The agents with a green check are finished, and the others are still working. Click anyone to see what they are doing.' : /left/i.test(text) ? 'The unfinished desks are what is left. After that I check everything together.' : /need/i.test(text) ? (ROOM ? 'Nothing right now.' : 'One decision: the almond croissant has two prices in the list. Which one is right?') : CANT.replace('goes to the agent and its', 'come to me, and my').replace('go to the agent and its', 'come to me, and my');
  function settle(now) { // Claude carries out what was asked, a few seconds later
    for (const r of asks) {
      const age = now - r.at; r.status = age < 2 ? 'queued' : age < 5 ? 'seen' : 'done'; if (r.status !== 'done' || r.told) continue;
      if (r.action === 'switch') { r.told = true; r.closed = now; if (r.model) runs.model = r.model; if (r.effort) runs.effort = r.effort; continue; }
      r.told = true; r.closed = now; const c = change[r.agent] ||= {}, a = all().find(x => x.id === r.agent);
      if (r.action === 'stop') { c.stopped = true; r.note = 'Stopped. A message wakes them up again.'; }
      if (r.action === 'fire') { c.fired = true; r.note = 'The desk is cleared.'; }
      if (r.action === 'message') { c.stopped = false; c.again = true; c.done = /wrap/i.test(r.text) || a && a.done !== undefined && now - T0 > a.done; }
      if (r.action === 'reassign') { Object.assign(c, { stopped: false, again: true, done: false }, r.role && { role: r.role }, r.effort && { effort: r.effort }, r.model && { model: r.model }); r.note = 'A replacement took over and carries on from the same progress.'; }
      if (r.action === 'ask') { r.note = leadSays(r.text); if (!ROOM && /codex|second opinion/i.test(r.text)) try { sessionStorage.demoCodex = now; } catch {} }
      if (r.action === 'hire') {
        const i = hired.length, role = r.role || r.text.split(/[.!?\n]/)[0].slice(0, 40), t = now - T0;
        hired.push({ id: 'new-' + i, name: NEW[i % NEW.length] + (i < NEW.length ? '' : ' ' + (1 + Math.floor(i / NEW.length))), role, seed: 131 + i * 97, from: t, done: t + 45, model: r.model || 'opus', effort: r.effort, brief: r.text, acts: [['read', 'Getting to know the project'], ['think', 'Thinking about the job'], ['write', 'Working on it'], ['report', 'Writing the report']],
          simple: 'You just hired me: ' + role + '.', left: 'Everything, I only just sat down.', report: 'This is where the real answer would be. **In the demo I only pretend to work.** In your own office, Claude gives the new agent your job and the background it needs, and you read its report here.' });
        r.note = NEW[i % NEW.length] + ' is on the way in.';
      }
    }
  }
  const events = (a, t) => { const n = Math.min(24, Math.max(1, Math.floor((Math.min(t, a.done ?? t) - a.from) / 7) + 1)), last = Math.floor((Math.min(t, a.done ?? t) - a.from) / 7); return Array.from({ length: n }, (_, i) => { const k = last - n + 1 + i, [kind, text] = a.acts[((k % a.acts.length) + a.acts.length) % a.acts.length]; return { t: Math.floor(T0 + a.from + k * 7), kind, text, call: 'c' + (k + a.seed), ...(kind === 'write' && { plus: 6 + (k * 7 + a.seed) % 30, minus: (k + a.seed) % 5 }) }; }); };
  // Screenshots of the bakery page, drawn by the office itself (sketch); only that chat has something to look at.
  const pictures = t => ROOM ? [] : all().filter(a => a.from < t).flatMap(a => events(a, t).filter(e => e.kind === 'run').slice(-5).map(e => ({ agent: a.id, key: e.call.slice(1) + '-0', t: e.t, name: `bakery-${e.call.slice(1)}.png`, call: e.call }))).sort((a, b) => a.t - b.t);
  // Files and checklists, made up as well; only the bakery has them.
  const files = t => ROOM ? [] : all().filter(a => a.from < t).flatMap(a => [['menu.html', 'changed', 34, 6], ['order-form.js', 'new', 88, 0], ['price list.xlsx', 'read', 0, 0]].map(([name, how, plus, minus], i) => ({ agent: a.id, key: String(i), name, how, plus: plus && plus + a.seed % 9, minus, path: 'C:\\Projects\\harbor-street-bakery\\' + name, calls: [], t: T0 - 60 * (i + 1) })));
  const plan = (texts, n, spent = 60) => ({ intro: '', items: texts.map((text, i) => ({ text, status: i < n ? 'completed' : i === n ? 'in_progress' : 'pending', ...(i <= n && { spent: i < n ? spent : spent / 3 }) })) });
  const clock = (s, t, over) => ({ t, on: 'tools', over, turn: [s * .4, s * .6], all: [s * .4, s * .6] }); // made up as well
  const lead = (r, now) => ({ activity: r.act ? { kind: r.act[0], text: r.act[1] } : null, last: r.act ? now : now - 900, resting: !r.act, model: MODELS.find(m => m[0] === runs.model)[1], modelId: runs.model, effort: runs.effort, context: 148200 + Math.floor((now - T0) * 40), window: 400000, tasks: r.act ? 1 : 0 });
  const MODELS = [['claude-opus-5-6', 'Opus 5.6'], ['claude-sonnet-5-6', 'Sonnet 5.6'], ['claude-haiku-5-5', 'Haiku 5.5'], ['claude-fable-5-2', 'Fable 5.2']], runs = { model: 'claude-opus-5-6', effort: 'high' };

  return (path, body) => {
    const now = Date.now() / 1000, t = now - T0; settle(now);
    if (path === '/api/file') throw new Error('This is a demo with made-up files. In a real office, this opens the file on your computer.');
    if (path === '/api/folder') throw new Error('This is a demo with a made-up folder. In a real office, this opens it on your computer.');
    if (path === '/api/codex') return { url: 'codex.html#k=demo&chat=demo-0' };
    if (path === '/api/setting') { const to = body.all ? set.all : set.here; if (body.value === null) delete to[body.name]; else to[body.name] = body.value; return structuredClone(set); }
    if (body) { if (path !== '/api/request') return { ok: true }; const r = { id: 'r' + asks.length, note: '', text: '', status: 'queued', ...body, at: now }; const a = all().find(x => x.id === r.agent); if (r.action === 'message' && a) r.answer = answerFor(a, r.text); if (r.action === 'fire' && a && live(a, a.id, t, now).status === 'done') { (change[a.id] ||= {}).fired = true; r.status = 'done'; r.told = true; r.closed = now; r.at = now - 60; } asks.push(r); return { id: r.id }; }
    if (path === '/api/offices') return { page: 1, offices: ROOMS.map((r, i) => ({ id: 'demo-' + i, title: r.title, project: r.project, here: i === ROOM, url: '#room=' + i, now, lead: lead(r, now), agents: (i === ROOM ? all() : r.agents.map((a, j) => ({ ...a, id: idOf(i, j) }))).filter(a => a.from < t).map(a => live(a, a.id, t, now)).filter(a => !a.fired) })) };
    const old = EARLIER.map(([title, project, days, agents, found, gone], i) => ({ id: 'was-' + i, title, project, stored: !gone, first: T0 - days * DAY - 5400, last: T0 - days * DAY, found, team: agents, agents: agents.map((a, j) => ({ ...live(a, 'was-' + i + '-' + j, 0, now), last: T0 - days * DAY, found })) }));
    if (path === '/api/history') return { history: old };
    const past = PAST && old.find(e => e.id === PAST);
    if (path === '/api/state') return past ? { session: { id: past.id, project: past.project, title: past.title }, listening: false, now, past: true, lead: { activity: null, last: past.last, resting: true }, agents: past.agents, requests: [] }
      : { session: { id: 'demo-' + ROOM, project: room.project, title: room.title }, codex: codex(now), listening: true, switch: { models: MODELS, efforts: ['low', 'medium', 'high', 'xhigh', 'max'] }, now, usage: { t: now - 20, limits: [{ name: '5-hour limit', used: 38, resets: T0 + 9400 }, { name: 'Weekly, all models', used: 21, resets: T0 + 300000 }] }, lead: { ...lead(room, now), clock: clock(260 + t, now) }, agents: all().filter(a => a.from < t).map(a => live(a, a.id, t, now)), requests: asks };
    if (path === '/api/pictures') return { pictures: past ? [] : pictures(t), files: past ? [] : files(t) };
    if (path.startsWith('/api/changes')) return { more: 0, changes: [{ t: T0 - 90, how: '', parts: [{ old: 12, new: 12, lines: [' <section id="menu">', '-  <h2>Our Products</h2>', '+  <h2>Fresh today</h2>', '+  <p>Baked every morning from 5 o\'clock.</p>', '   <ul class="cakes">'] }] }] };
    if (path.startsWith('/api/picture?') || path.startsWith('/api/media?')) return { url: sketch(+path.match(/key=(\d+)/)[1]) };
    const id = path.split('=').pop();
    if (id === 'lead') return past ? { id, report: past.found, replies: [], events: [], chat: [{ t: past.first, who: 'me', text: past.title + ', please.' }, { t: past.last, who: 'them', text: past.found }] } : { id, plan: ROOM ? null : { ...plan(['Agree on the pages', 'Hand out the work', 'Review each part', 'Put the site together'], 2, 130), intro: 'I will split the bakery website between the team, then put it together.' }, clock: clock(260 + t, now), suggest: ROOM ? null : { t: T0 - 5, text: 'Can the order form take pickup times too?' }, report: '', replies: [], events: Array.from({ length: 5 }, (_, i) => ({ t: Math.floor(T0) - 40 + i * 8, kind: 'read', text: (room.act || ['', 'Waiting for you'])[1] })), chat: room.say.map(([who, text, media = []], i) => ({ t: T0 - 900 + i * 60, who, text, media })), flow: ROOM ? [] : [
      { t: T0 - 835, who: 'mid', text: 'The first pages are back from the team. I’ll check them on a phone and a laptop before you see them.', media: [] },
      { t: T0 - 830, who: 'did', steps: [{ call: 'f1', sum: 'run', text: 'Build the site' }, { call: 'f2', sum: 'run', text: 'Take pictures at phone and laptop size' }, { call: 'f3', sum: 'read', name: 'menu.html', text: 'Reading menu.html' }] }] };
    if (past) { const j = +id.split('-').pop(), a = past.team[j]; return { id, replies: [], brief: a.brief, report: past.found, events: [] }; }
    const a = all().find(x => x.id === id), s = live(a, id, t, now);
    return { id, plan: ROOM ? null : plan(['Read what is there', 'Do the work', 'Check it in a browser', 'Write the report'], s.status === 'done' ? 4 : Math.min(3, Math.floor((t - a.from) / 60))), clock: clock(s.last - s.started, s.last, s.status === 'done'), brief: a.brief, report: s.status === 'done' ? a.report : null, events: events(a, t), replies: asks.filter(r => r.agent === id && r.action === 'message' && now - r.at > 9).map(r => ({ t: r.at + 9, text: r.answer, answer: true })) };
  };
})();
addEventListener('DOMContentLoaded', () => { // says what this is, and where to get it
  const tag = document.createElement('p'); tag.id = 'demo-tag';
  tag.innerHTML = '<span>Live demo. These agents are made up, so click anything.</span> <a href="https://github.com/quentin-drucker/pixel-office-for-ai-agents">Get it for Claude Code</a>';
  document.body.append(tag);
});
