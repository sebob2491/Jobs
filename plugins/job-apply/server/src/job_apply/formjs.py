"""JavaScript run inside each frame to describe the form a person is looking at.

Every control gets a stable `data-ja-id` attribute so later fill/click calls can
find it again. Radio buttons and same-named checkboxes are reported as one
group field whose members are tagged `<group id>.<index>`.
"""

# A button in a sign-in form and nothing more: the nearest box around it that holds a shown password
# box holds just that one, at most one box to type in (the email or user name) and check boxes
# ("Remember me"), and the button comes after the password. What it sends is the sign-in, whatever
# it reads: SuccessFactors' sign-in button is "Submit". Put into EXTRACT_JS and ELEMENT_INFO_JS.
SIGN_IN_FORM_JS = r"""
  // an element's form, where it's a real one: a web component's own "form" property can be anything (UKG
  // Pro's "Create account" button's, live, Oct 2026: no elements to go through, and the click threw)
  const formOf = (el) => (el.form instanceof HTMLFormElement ? el.form : null);
  const signInForm = (el) => {
    const shown = (e) => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
    const passwords = (n) => [...n.querySelectorAll('input[type="password"]')].filter(shown);
    let box = null;
    for (let n = el.parentElement; n && n !== document.documentElement; n = n.parentElement) {
      if (passwords(n).length) { box = n; break; }
    }
    if (!box || passwords(box).length !== 1) return false;
    if (!(passwords(box)[0].compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)) return false;
    const boxes = [...box.querySelectorAll('input, select, textarea, [role="combobox"], [role="listbox"], '
      + '[role="radio"], [role="textbox"], [contenteditable="true"]')].filter((e) => shown(e)
      && !(e.tagName === 'INPUT' && /^(hidden|submit|button|image|reset|password|checkbox)$/i.test(e.type || '')));
    return boxes.length <= 1 && boxes.every((e) => e.tagName === 'INPUT' && /^(text|email)$/i.test(e.type || 'text')
      && !/combobox|listbox/i.test(e.getAttribute('role') || ''));
  };
"""

# Dialogs open over the page (Eightfold's notice about its AI screening, opened as the resume
# goes up): shown, drawn on top, and modal (aria-modal, an alert, or over the window's middle).
# Not one off the window (a side panel slid away), nor one holding boxes of its own (the form
# itself: Paycom's Quick Apply, a sign-in pop-up), nor a box's own pop-up (a date picker's
# calendar, a country list, what a box's aria-controls opens), nor one with nothing to press (a
# loading overlay). In a frame, only one over boxes there (not a chat widget's frame). Each with
# its heading, its words, and whether it's a cookie banner (by its names, or words about cookies
# up front). Put into EXTRACT_JS and NOTICE_OVER_JS.
OPEN_DIALOGS_JS = r"""
  const openDialogs = () => {
    const words = (n) => (n ? (n.innerText || n.textContent || '') : '').replace(/\s+/g, ' ').trim();
    const drawn = (n) => {
      for (; n && n.nodeType === 1; n = n.parentElement) {
        const s = getComputedStyle(n);
        if (s.visibility === 'hidden' || Number(s.opacity) < 0.1) return false;
      }
      return true;
    };
    const BOX = 'input:not([type="hidden"]):not([type="button"]):not([type="submit"]):not([type="reset"]):not([type="image"]), '
      + 'select, textarea, [role="combobox"], [role="textbox"], [role="radio"], [role="checkbox"], [role="switch"]';
    const PRESS = 'button, [role="button"], a[href], input[type="submit"], input[type="button"]';
    const COOKIE_NAMES = /cookie|onetrust|cybot|truste|gdpr/i;
    const named = (n) => COOKIE_NAMES.test(`${n.id || ''} ${typeof n.className === 'string' ? n.className : ''} ${n.getAttribute('aria-label') || ''}`);
    const out = [];
    const boxes = [...document.querySelectorAll(BOX)].filter((b) => b.getClientRects().length > 0);
    for (const d of document.querySelectorAll('[role="dialog"], [role="alertdialog"], dialog[open]')) {
      if (out.some((o) => o.el.contains(d)) || !d.getClientRects().length || !drawn(d)) continue;
      const r = d.getBoundingClientRect();
      const left = Math.max(r.left, 0), right = Math.min(r.right, innerWidth);
      const top = Math.max(r.top, 0), bottom = Math.min(r.bottom, innerHeight);
      if (right - left < 40 || bottom - top < 40) continue;
      const hit = document.elementFromPoint((left + right) / 2, (top + bottom) / 2);
      if (!hit || !d.contains(hit)) continue;  // under something else
      const middle = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
      let modal = d.getAttribute('aria-modal') === 'true' || d.getAttribute('role') === 'alertdialog' || (!!middle && d.contains(middle));
      try { modal = modal || d.matches(':modal'); } catch (e) { /* a browser without :modal */ }
      if (!modal || boxes.some((b) => d.contains(b)) || (window !== window.top && !boxes.length)) continue;
      if (d.querySelector('[role="grid"], [role="listbox"]') || (d.id && document.querySelector(
        `[aria-controls~="${CSS.escape(d.id)}"], [aria-owns~="${CSS.escape(d.id)}"]`))) continue;
      if (![...d.querySelectorAll(PRESS)].some((b) => b.getClientRects().length > 0)) continue;  // a loading overlay
      const labelled = (d.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
        .map((i) => words(document.getElementById(i))).join(' ').trim();
      const heading = (labelled || (d.getAttribute('aria-label') || '').trim()
        || words(d.querySelector('h1, h2, h3, h4, h5, h6, [role="heading"], legend'))).slice(0, 200);
      const text = words(d).slice(0, 3000);
      const cookie = named(d) || !!(d.parentElement && d.parentElement.closest('[id*="cookie" i], [class*="cookie" i], '
        + '[id*="onetrust" i], [id*="cybot" i], [id*="truste" i], [id*="gdpr" i]')) || /cookie/i.test(`${heading} ${text.slice(0, 300)}`);
      out.push({ el: d, heading, text, cookie });
    }
    return out;
  };
"""

# Oracle's pills ("cx-select-pill-section" buttons: a question's choices drawn as buttons): whether one is chosen. An
# aria-pressed or aria-checked of "false" says not chosen, whatever else; "true" says chosen. Else a class ending in
# "--selected", "--checked" or "--chosen" (every Oracle page we hold marks a chosen pill so; never "--active", which is
# often focus or hover), else an icon whose class names a check, tick, remove or close (word by word, so "checkbox"
# isn't one). A plus, info, chevron or unknown icon says nothing: a pill read as chosen is neither answered nor asked,
# and never pressed. Put into EXTRACT_JS, and CHOICE_ON_JS for the browser's read-back.
PILL_ON_JS = r"""
  const pillOn = (m) => {
    if (!m.classList || !m.classList.contains('cx-select-pill-section')) return false;
    const said = ['aria-pressed', 'aria-checked'].map((a) => (m.getAttribute(a) || '').trim().toLowerCase());
    if (said.includes('false')) return false;
    if (said.includes('true')) return true;
    if ([...m.classList].some((c) => /--(?:selected|checked|chosen)$/i.test(c))) return true;
    // (an icon's class read as an attribute: an SVG's className isn't a string)
    const words = (el) => (el.getAttribute('class') || '').replace(/([a-z])([A-Z])/g, '$1 $2').toLowerCase()
      .split(/[^a-z0-9]+/);
    return [...m.querySelectorAll('[class]')].some((i) => {
      const w = words(i);
      const icon = i.tagName.toLowerCase() === 'svg' || w.some((x) => /^(?:icon|ico|glyph)$|icon$/.test(x));
      return icon && w.some((x) => /^(?:check|checked|checkmark|tick|ticked|remove|close)$/.test(x));
    });
  };
"""

# Is this document one of Phenom's (Michaels, Five Below, the Venetian: its own careers sites and the application on
# them)? Its marks are on every page of its sites that was saved, and on none of 7,000 pages of others. What its forms
# alone need read (rows with no number, ticks named by the page's heading, calendars' text boxes, "Fill Out
# Application") is read nowhere else: each box says so (`phenom`), and what follows asks the box
PHENOM_JS = r"""
  const PHENOM = !!window.phApp || !!document.querySelector('[data-ph-id], [data-ph-at-id]');
"""

# What a Phenom form says where it didn't take the file put in its resume box: the red words it draws in the resume's own
# part in place of the file's name ("Unable to upload the file. Please choose another one.": the Venetian's, live, Dec
# 26; its script draws them there only while it holds no file), whatever the box itself still holds. "" for none
NOT_TAKEN_JS = r"""
  const notTaken = (box) => {
    const part = PHENOM && box.closest('.resume-section');
    const said = !part ? [] : [...part.querySelectorAll('.text-danger')].filter((x) => x.getClientRects().length > 0)
      .map((x) => (x.innerText || '').replace(/\s+/g, ' ').trim()).filter(Boolean);
    return said.length ? said[0].slice(0, 200) : '';
  };
"""

# The button at the foot of a step of Phenom's newer form ("phff": Michaels), whose last step's says "Continue" as every
# step's does, and sends the application (the page's handleSubmit posts isLastStep true: read Dec 26). Whether the step
# on show is the last is read from what the page itself goes by: the form it keeps in sessionStorage, as text or as
# LZString.compress packs it: `stepConfigKeys` (the steps' order) and each box's step (`uiSchema[box].nav`), beside the
# step its own component says it shows. phffSends(button): "" where another step is sure to follow (or it's no such
# button), "last", or "unknown" where it can't be told: held as the Submit, never pressed as a step.
PHFF_JS = r"""
  const phffUnpack = (s) => {
    let at = 0, left = 0, v = 0, wide = 3, room = 4;
    const bits = (n) => {
      let r = 0;
      for (let i = 0; i < n; i++) {
        if (!left) { v = s.charCodeAt(at++); left = 16; }
        r |= ((v >> --left) & 1) << i;
      }
      return r;
    };
    const wider = () => { if (!room) { room = 2 ** wide; wide++; } };
    const first = bits(2);
    if (first > 1) return '';
    let w = String.fromCharCode(bits(first ? 16 : 8));
    const seen = ['', '', '', w], out = [w];
    while (at <= s.length) {
      let c = bits(wide);
      if (c === 2) return out.join('');
      if (c < 2) { seen.push(String.fromCharCode(bits(c ? 16 : 8))); c = seen.length - 1; room--; wider(); }
      if (c > seen.length) return '';
      const e = c < seen.length ? seen[c] : w + w[0];
      out.push(e); seen.push(w + e[0]); room--; wider();
      w = e;
    }
    return '';
  };
  const phffForm = () => {
    // (of several jobs' forms opened in this tab, the one of the job the page is for: its number ends the entry's name)
    const app = window.phApp || {}, said = app.ddo && app.ddo.response && app.ddo.response.response;
    const job = String(said && said.jobData && said.jobData.jobSeqNo || app.jobSeqNo
      || new URLSearchParams(location.search).get('jobSeqNo') || '');
    let names = Object.keys(sessionStorage).filter((k) => k.startsWith('schema_'));
    if (job) names = names.filter((k) => k.endsWith('_' + job));
    if (names.length !== 1) return null;
    const kept = sessionStorage.getItem(names[0]) || '';
    if (!globalThis.__jaPhff || globalThis.__jaPhff.kept !== kept) {
      let form = null;
      try { form = JSON.parse(/^\s*\{/.test(kept) ? kept : phffUnpack(kept)); } catch (e) { /* not read */ }
      globalThis.__jaPhff = { kept, form };
    }
    return globalThis.__jaPhff.form;
  };
  const phffStep = () => {
    const form = phffForm(), kept = form && form.schema;
    if (!kept || !kept.uiSchema || !Array.isArray(form.stepConfigKeys)) return 'unknown';
    const low = (x) => String(x || '').trim().toLowerCase();
    const off = (k) => !!(kept.stepConfig && kept.stepConfig[k] && kept.stepConfig[k].inActive === true);
    const steps = form.stepConfigKeys.filter((k) => !off(k)).map(low);
    const names = Object.keys(kept.uiSchema).filter((k) => kept.uiSchema[k] && kept.uiSchema[k].nav)
      .sort((a, b) => b.length - a.length);
    const boxes = new Set(), given = new Set();
    for (const el of document.querySelectorAll('[id^="phff-field-"]')) {
      const id = el.id.slice('phff-field-'.length);
      // (a job's or school's row has names of its own, which may be another step's box's too: "title-0")
      if (!el.getClientRects().length || /-\d+(?:[-_]|$)/.test(id)) continue;
      const name = names.find((k) => id === k || id.startsWith(k) && /[-_]/.test(id[k.length]))
        || names.find((k) => id.endsWith('-' + k));
      if (name) boxes.add(low(kept.uiSchema[name].nav));
    }
    // (and the step its own component was given: the word that counts, where the boxes don't say another)
    let looked = 0;
    const walk = (v) => {
      if (!v || typeof v !== 'object' || looked++ > 20000) return;
      const data = v.component && v.component.props && v.component.props.formFieldData;
      if (data && typeof data.stepName === 'string' && data.stepName) given.add(low(data.stepName));
      if (v.component) walk(v.component.subTree);
      if (Array.isArray(v.children)) v.children.forEach(walk);
    };
    for (const el of document.querySelectorAll('section[data-widget*="apply-flow"], section[data-widget*="apply-flow"] [data-widget]')) {
      if (el.getClientRects().length) walk(el._vnode);
    }
    const here = given.size ? given : boxes;
    if (here.size !== 1 || given.size && boxes.size && !boxes.has([...given][0])) return 'unknown';
    const at = steps.indexOf([...here][0]);
    return at < 0 ? 'unknown' : at === steps.length - 1 ? 'last' : '';
  };
  const PHFF_NEXT = '#phff-next-button, .phff-sticky-bottom .phff-btn, .phff-bottom-navigation-buttons .phff-btn';
  const phffSends = (el) => {
    if (!PHENOM || !el.matches(PHFF_NEXT))
      return '';
    const says = (el.innerText || el.getAttribute('aria-label') || '').trim();
    if (/^(?:back|previous|cancel|close|exit|save (?:(?:and|&) (?:exit|close|finish later)|for later|draft|progress))\b/i.test(says)) return '';
    try { return phffStep(); } catch (e) { return 'unknown'; }
  };
"""

# Whose details a box asks for: the applicant's own unless the page says for sure whose else, in one of two ways.
#   - A heading, a legend or a bold or plain line whose name (what stands before its first bracket, colon, dash, full
#     stop or comma) is one of SURE's, whatever its note says: "References: list 3 persons not related to you". A line
#     that is no heading counts, before the applicant's own name was asked, only right over the boxes or over one that
#     asks how they know the applicant, never in a posting's words over an application that takes a resume.
#   - One that is only about any other person (PEOPLE: "Recruiter", "Current Supervisor"), or a box named for someone
#     else ("Emergency Contact Name"), only once the form has asked the applicant's own of the same (or, of a heading,
#     beside a "Relationship"): before that it is the posting's, a job's title or an employer's name.
# Never the words of a choice beside its tick ("Friend"), nor a job's own number ("Job reference: JR-20431").
# A part ends at the heading of another, a line that is the applicant's part by name, a statement to sign or the end of
# its container (a heading's own section: at a line after it over what the applicant hasn't been asked yet); never at a
# note, a sentence or a box no list knows. One begun by a line that is no heading takes only
# the boxes of someone's details, and ends as well at a line over what the applicant hasn't been asked yet, once it had
# its phone or email. A box's `section` then is the part's own name, whole (autofill.another_persons reads both kinds).
SURE = (r"references?(?! (?:numbers?|codes?|ids?|no)\b)|(?:medical )?emergency contacts?(?: (?:and )?medical)?|"
        r"in (?:the )?(?:case|event) of (?:an )?emergency|"
        r"(?:person to )?(?:notify|contact|call) in (?:an )?emergency|emergency (?:information|info|details|notification)|"
        r"person to (?:notify|contact|call)|next of kin|spouses?(?: (?:or )?partners?)?|domestic partners?|"
        r"parents? (?:or )?(?:legal )?guardians?|legal guardians?|"
        r"guardians?(?= (?:s )?(?:contact )?(?:info|information|details?|name)\b)|"
        r"witness(?:es)?|beneficiar(?:y|ies)|depend[ae]nts?(?! (?:up)?on\b)|"
        r"relatives (?:who (?:are )?)?(?:currently )?(?:employed|work(?:ing)?)")
PEOPLE = (SURE + r"|parents?|guardians?|mothers?|fathers?|husbands?|wife|referees?|referr\w+|recommenders?|kin|"
          r"emergency|sons?|daughters?|siblings?|brothers?|sisters?|friends?|relatives?|relations?|households?|"
          r"co ?applicants?|co ?signers?|colleagues?|co ?workers?|"
          r"landlords?|neighbou?rs?|roommates?|acquaintances?|someone|somebody|anyone|another person|other (?:person|people)|"
          r"contact person|(?:alternat(?:e|ive)|secondary|backup|other|additional) contacts?"
          r"(?! (?:info(?:rmation)?|details?|numbers?)\b)|supervisors?|managers?|boss(?:es)?|partners?|child(?:ren)?|"
          r"physicians?|doctors?|dentists?|recruiters?|agenc(?:y|ies)|agents?|interviewers?|"
          r"family(?! (?:or )?(?:last ?name|surname|name)s?\b)|representatives?|attorneys?|lawyers?|"
          r"translators?|preparers?|mentors?|teachers?|professors?|caregivers?|contacts")
# (the only words that may stand beside theirs in such a name)
FILLER = ("a an the of or and to in for by at is are who whom with this that your my our their his her please list "
          "provide give enter add name names full first last phone telephone number numbers email address info "
          "information detail details contact contacts person persons people section part one two three four five second "
          "third primary secondary alternate additional current present former previous prior past most recent immediate "
          "direct professional personal work working employment business character academic job legal domestic minor under "
          "18 notify call relationship employed employee employees here us we will can should after offer least last hiring "
          "staffing members if any only required optional applicant applicants candidate form data new hire other")
# (a job's own number, which is nobody's, alone on its line: "Reference: 12345", "Job Reference (JR-20431)". Never
# another reference's: "Reference 001", "Job Reference 1")
NUMBERED = (r"^\W*(?:(?:job|vacancy|position|posting|requisition|req) )?reference\b\W*(?:(?:no|number|id|code)\b\W*)?"
            r"(?:[a-z]{1,5}[-_/]?\d{2}[\w/-]*|\d{4,})\W*$")
WHOSE_JS = r"""
  {
  const words = (t) => ` ${t.toLowerCase().replace(/['\u2019]s?\b/g, ' ').replace(/[^a-z\d]+/g, ' ').trim()} `;
  const FILLER = new Set(`/*FILLER*/`.split(' '));
  const SURE = / (?:/*SURE*/)(?= )/, PEOPLE = / (?:/*PEOPLE*/)(?= )/;
  // a part's name: past its number ("Step 4: References"), and before its note
  const nameOf = (t) => t.replace(/^\W*(?:(?:step|section|part|page)\s+\w+(?: of \d+)?|(?:employment |job )?application|\d+)\s*[.:)\u2013\u2014-]\s*/i, '')
    .split(/\s+-|-\s+|\s*[([:;.,\u2013\u2014]/)[0].trim();
  const NUMBERED = /(?:/*NUMBERED*/)|^\W*job reference\b/i;
  const about = (t, whom) => {
    if (NUMBERED.test(t)) return false;
    const name = words(nameOf(t)), rest = whom ? name.replace(new RegExp(whom, 'g'), ' ') : name;
    return name.length <= 82 && (!whom || rest.length < name.length) && rest.split(' ').every((w) => !w || FILLER.has(w) || /^(?:\d{1,2}(?:st|nd|rd|th)?|[a-z])$/.test(w));
  };
  const LISTS_THEM = /^(?:please )?(?:list|provide|give|enter|name)\b.{0,60}\breferences?\b/i;
  const KNOWS_THEM = /\brelationship\b|\byears? known\b|\bhow (?:long|do you know)\b/i;
  const THEIR_OWN = /\b(?:your (?:own|details|information|name)|applicant|candidate|signature|certif|acknowledge?ment|agreement|attestation|disclosure|voluntary|equal|education|employment|experience|questions?|questionnaire|resume)/i;
  const THEIRS_AGAIN = /\bsignature\b|\bi (?:hereby |also )?(?:certify|attest|agree|acknowledge|declare)\b|\bhave you ever\b|\bare you (?:legally|authori[sz]ed|at least|willing|able|an? |18|currently)/i;
  const SAID_AGAIN = new RegExp(THEIRS_AGAIN.source + '|\\b(?:is|are) true\\b|\\bavailable (?:up)?on request\\b', 'i');
  const OWN_PART = /^\W*(?:applicant|candidate|terms|disclaimer|authori[sz]ation|declaration|certification|signature|(?:(?:your|my|the) )?(?:(?:applicant|candidate)(?:['\u2019]?s)?|personal|your|my) (?:(?:own|personal|contact|home|mailing|current) )*(?:information|info|details|data|address|statement|signature|certification))\W*$/i;
  const A_NOTE = /[.!]\W*$|^\W*(?:please|required|optional|all|note)\b/i;
  const JUST_A_NUMBER = /^\W*(?:(?:contact|person|name) )?#?\d*\W*$/i;
  // which of someone's details a box asks for, by its own label; '' for any other box
  const detailOf = (label) => {
    const l = label.replace(/\([^)]*\)/g, ' ');
    if (l.length > 60 || /\b(?:compan(?:y|ies)|employer|school|college|university|business|user ?name|file|job|position|title|date|type)\b/i.test(l)) return '';
    return /\be-?mail\b/i.test(l) ? 'email' : /\bphone|\bmobile\b|\bcell|\btelephone|\b(?:contact|home|work) number\b/i.test(l) ? 'phone'
      : /\bname\b|^\W*(?:first|last|middle|surname)\W*$/i.test(l) ? 'name'
      : /\baddress\b|\bstreet\b|^\W*(?:city|state|zip|postal|county|country|province)\b/i.test(l) ? 'address' : '';
  };
  // the words between two elements, each text apart ("<b>Terms</b>I certify"), or as they stand (`apart` '')
  const between = (a, b, apart = ' ') => {
    const r = document.createRange(), said = []; a.contains(b) ? r.setStart(a, 0) : r.setStartAfter(a); r.setEndBefore(b);
    for (const w = document.createTreeWalker(r.commonAncestorContainer, NodeFilter.SHOW_TEXT); w.nextNode();) if (r.intersectsNode(w.currentNode)) said.push(w.currentNode.data);
    return clean(said.join(apart));
  };
  // 0.4.89's reading of references, emergency contacts and next of kin, kept as a floor under whoseBoxes: a box it gave
  // to one of them is never filled as the applicant's by what the rest makes of the page. A heading's boxes, or those
  // of a plain line over words that ask how they know the applicant, are theirs up to a heading as high, or one of the
  // applicant's own part (`own`: the lines that name the applicant outright, "Your Information", end it as well)
  const OF_OTHERS = new RegExp('^(?:(?:professional|personal|work|employment|business|character|your|my|list|of|please|provide|'
    + 'enter|add|at|least|one|two|three|first|second|third|the|other|contact|\\d+) )*(?:references?|emergency contacts?(?: person)?|'
    + 'next of kin|person to notify)(?: (?:information|details|contacts?|list|section|one|two|three|#? ?\\d+))*\\s*(?:[(:\u2013\u2014-].*)?$', 'i');
  const follows = (a, b) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
  const peoplesParts = (own) => {
    const HEADS = 'h1, h2, h3, h4, h5, h6, [role="heading"]', its = (t) => OF_OTHERS.test(t) && !NUMBERED.test(t);
    const step = (el) => el.closest('nav, a, button, [role="tablist"], [role="navigation"]')
      || el.closest('li') && !el.closest('li').querySelector('input, select, textarea');
    const all = [...document.querySelectorAll(HEADS)].filter(visible)
      .map((el) => ({ el, t: txt(el), level: +(/^H([1-6])$/.exec(el.tagName) || [])[1] || +el.getAttribute('aria-level') || 7 }));
    const of = all.filter((h) => h.t.length <= 120 && its(h.t) && !step(h.el));
    const controls = [...document.querySelectorAll('input:not([type="hidden"]), select, textarea')];
    for (const el of document.querySelectorAll('p, div, span, strong, b, label, td, th')) {
      const t = el.childElementCount > 1 || el.textContent.length > 400 ? '' : clean(el.textContent);
      if (!t || t.length > 160 || !its(t) && !LISTS_THEM.test(t) || el.htmlFor || !visible(el) || step(el)
          || el.closest(HEADS) || of.some((h) => h.el.contains(el))) continue;
      const next = controls.filter((x) => follows(el, x)).slice(0, 8).pop(), r = document.createRange();
      if (!next) continue;
      r.setStartAfter(el); r.setEndBefore(next);
      if (KNOWS_THEM.test(clean(r.toString()))) of.push({ el, t, level: 8 });
    }
    return of.map((h) => ({ ...h, asked: [], ends: [own.find((x) => follows(h.el, x.el)), all.find((x) => follows(h.el, x.el) && !h.el.contains(x.el)
      && !OF_OTHERS.test(x.t) && !JUST_A_NUMBER.test(x.t) && (x.level <= h.level || THEIR_OWN.test(x.t)))].filter(Boolean) }));
  };
  const partOver = (parts, el, label, section) => {
    const head = parts.filter((h) => follows(h.el, el) && !h.ends.some((x) => follows(x.el, el))).pop();
    if (!head || /\b(?:your|applicant|candidate)\b/i.test(label) || /\b(?:reference|emergency contact|next of kin)/i.test(section)
        || THEIRS_AGAIN.test(label) || THEIRS_AGAIN.test(between(head.el, el, ''))) return '';  // (as 0.4.89 read them)
    const said = head.t.length > 80 ? 'References' : head.t, had = head.asked.filter((l) => l === label.toLowerCase()).length;
    head.asked.push(label.toLowerCase());
    return had ? `${said.replace(/[\s:]+$/, '')} ${had + 1}` : said;
  };
  const whoseBoxes = () => {
    if (!new RegExp(PEOPLE.source.slice(1, -5).replace(/ /g, '\\W'), 'i').test(document.body.innerHTML)) return;
    const boxes = fields.filter((f) => fieldEls.get(f)).map((f) => ({ f, el: fieldEls.get(f), label: clean(f.label || ''), detail: detailOf(clean(f.label || '')), form: fieldEls.get(f).closest('form') }))
      .sort((a, b) => (follows(a.el, b.el) ? -1 : 1));
    // (a choice's own words, wherever its tick, its box or its list stands: "Friend", "Domestic Partner")
    const choices = new Set(fields.flatMap((f) => [...f.options || [], f.value, /^(?:checkbox|radio)$/.test(f.kind) ? f.label : ''])
      .filter((o) => typeof o === 'string' && o).map(bare));
    // the page's lines, in order: its headings and legends, and whatever else holds one line alone
    const lines = [], HEAD = 'h1, h2, h3, h4, h5, h6, [role="heading"]', GROUP = ':is(section, [role="group"], [role="region"])[aria-label]';
    const inside = new Map(), controls = (el) => inside.get(el) || inside.set(el, [...el.querySelectorAll(CONTROL)]).get(el);  // (each asked once)
    for (const el of document.querySelectorAll(`${HEAD}, legend, p, div, span, strong, b, u, label, td, th, dt, summary, caption, mat-card-title, :is(a, button)[aria-expanded="true"], ${GROUP}`)) {
      const real = el.matches(HEAD), group = !real && el.matches(GROUP), legend = group || el.tagName === 'LEGEND', last = lines[lines.length - 1];
      if (!real && !group && (!legend && el.closest('legend') || el.childElementCount > 1 || el.textContent.length > 400 || el.htmlFor || el.querySelector(`a, legend, ${HEAD}, ${CONTROL}`)) || last && last.el.contains(el) && last.within !== last.el) continue;
      const t = group ? clean(el.getAttribute('aria-label')) : txt(el);
      if (!t || !real && !legend && !el.matches('b, strong') && !el.querySelector('b, strong') && choices.has(bare(t)) || !visible(el)) continue;
      // (never a list of the form's steps, nor a link)
      const li = el.closest('li'), round = el.parentElement;
      if (el.closest('nav, a:not([aria-expanded="true"]), [role="tablist"], [role="navigation"]') || el.parentElement.closest('button') || li && !li.querySelector(CONTROL) && !(real && li.parentElement.querySelector(CONTROL))) continue;
      let holds = group ? el : el.closest(legend ? 'fieldset' : el.localName === 'caption' ? 'table' : 'fieldset, section, details, [role="group"], [role="region"], [role="tabpanel"]');
      const asks = holds ? controls(holds).filter((c) => c.type !== 'radio' && c.type !== 'checkbox').length : 0;
      if (legend && !asks) continue;  // (the frame Material UI draws round a box, or a question with its ticks)
      if (!real && !(holds && controls(holds).length)) {
        // (or the plain box round it and its boxes, but for a row of several like it)
        for (holds = round; holds && !controls(holds).length; holds = holds.parentElement);
        const next = holds && holds.nextElementSibling, its = holds ? controls(holds) : [];
        if (!holds || holds.matches('form, body') || its.length < 2 || !follows(el, its[0]) || next && holds.className && next.className === holds.className) holds = null;
      }
      lines.push({ el, t, rank: real ? +(/^H([1-6])$/.exec(el.tagName) || [])[1] || +el.getAttribute('aria-level') || 7 : legend ? 0 : 8,
        // (one of several of a posting's, or of a card's: not right over the boxes)
        apart: !real && !legend && !round.querySelector(CONTROL) && round.childElementCount > 1,
        bold: legend || el.matches('b, strong') || !!el.querySelector('b, strong'), one: legend && asks < 2, within: real ? null : holds, block: real && asks ? holds : null });
    }
    // (a box's label is no line of its own: the one it has, or the last of its words before it, and never an "Address"
    // over the label "Address*")
    const said = new Map();
    for (const x of lines) if (x.rank === 8) said.set(bare(x.t), [...said.get(bare(x.t)) || [], x]);
    for (const b of boxes) {
      const l = labelEl(b.el), its = (said.get(bare(b.label)) || []).filter((x) => !x.label && (l ? l.contains(x.el) || x.el.contains(l) : follows(x.el, b.el))).pop();
      if (its) its.label = true;
    }
    const title = words(document.title || ''), asked = new Map(), own = new Set(), times = {};  // (what the applicant was asked, by form; and their boxes' labels)
    const has = (b, detail) => (asked.get(b.form) || '').includes(detail);
    const parts = peoplesParts(lines.filter((l) => !l.label && OWN_PART.test(l.t) && /\b(?:your|my|applicant|candidate)/i.test(l.t)));
    let part = null, named = null, k = 0;
    const starts = (l, i) => {
      const sure = about(l.t, SURE), next = boxes.slice(i, i + 8), own = has(boxes[i], 'name') || has(boxes[i], 'job') && /supervisor|manager|employer/i.test(l.t);
      if (l.t.length > 200 || !sure && !LISTS_THEM.test(l.t) && (l.rank === 1 || !about(l.t, PEOPLE) || title.includes(words(nameOf(l.t))))) return false;
      if (sure && l.rank < 8) return true;
      const known = next.some((b) => KNOWS_THEM.test(b.label) && b.form === next[0].form);
      return own || known || sure && !l.apart && !boxes.slice(i).some((b) => b.f.kind === 'file');
    };
    boxes.forEach((b, i) => {
      while (part && part.within && !part.within.contains(b.el)) part = part.sure && part.outer;
      for (; k < lines.length && follows(lines[k].el, b.el); k++) {
        if (lines[k].label) continue;
        const l = lines[k], sure = about(l.t, SURE) || LISTS_THEM.test(l.t);
        if ((sure || !part || !part.sure) && starts(l, i)) {
          part = { ...l, sure, had: new Set(), outer: l.within && part };
        } else if (part && !JUST_A_NUMBER.test(l.t)) {
          const past = part.block && !part.block.contains(l.el) && b.detail && !own.has(bare(b.label))
            && !part.had.has(b.detail === 'email' ? 'phone' : b.detail) && !A_NOTE.test(l.t);
          if (past || (l.one ? OWN_PART.test(l.t) : l.rank && l.rank < 8 ? l.rank <= part.rank || THEIR_OWN.test(l.t) && !A_NOTE.test(l.t) && !PEOPLE.test(words(l.t))
            : OWN_PART.test(l.t) && (part.had.size || part.rank === 8)
              || part.rank === 8 && (b.detail && !has(b, b.detail) && (l.bold || !A_NOTE.test(l.t)) && (part.had.size ? part.had.has('phone') : b.detail !== 'name')
                || part.had.size && THEIR_OWN.test(l.t) && !A_NOTE.test(l.t) && !PEOPLE.test(words(l.t)) && l.t.length <= 60))) part = null;
        }
        if (l.rank < 8 || OWN_PART.test(l.t)) named = null;
      }
      if (part && SAID_AGAIN.test(between(part.el, b.el))) part = null;
      const { f, label, detail } = b, its = /\b(?:your|applicant|candidate)\b/i.test(label) || SAID_AGAIN.test(label);
      if (f.row || f.other_row || ['radio_group', 'checkbox_group', 'checkbox', 'radio', 'file'].includes(f.kind)) return;
      const over89 = partOver(parts, b.el, label, f.section || '');
      const theirs = !its && part && (part.sure ? part.rank < 8 || detail || KNOWS_THEM.test(label) : detail && (detail === 'name' || has(b, detail) || part.had.has('name')));
      if (!theirs && part && !part.sure && detail) part = null;  // (their own address, asked for the first time)
      if (!theirs && over89) { if (over89 !== label) f.section = over89; return; }
      if (theirs) part.had.add(detail === 'email' ? 'phone' : detail);
      if (!its && !part && about(label, PEOPLE)) { if (detail === 'name' || !detail) named = { t: nameOf(label) }; return; }
      const next = !its && !part && named && detail && about(label) && has(b, detail) && (detail !== 'name' || /\b(?:last|middle)\b/i.test(label));
      if (/\b(?:company|employer|job title)\b/i.test(label)) asked.set(b.form, `${asked.get(b.form) || ''} job`);
      if (!theirs && !next) { if (detail) asked.set(b.form, `${asked.get(b.form) || ''} ${detail}`); if (detail) { named = null; own.add(bare(label)); } return; }
      if (about(f.section || '', SURE)) return;  // (its own part says whose)
      // (the second to ask the same under one name is the next one's: an answer for the first is never its)
      const over = theirs ? part : named, said = (over.sure ? '' : 'Another person: ') + (over.t.length > 80 ? about(over.t, SURE) ? nameOf(over.t) : 'References' : over.t);
      const key = `${said} | ${label.toLowerCase()}`, n = times[key] = (times[key] || 0) + 1;
      const section = n > 1 ? `${said.replace(/[\s:]+$/, '')} ${n}` : said;
      if (section !== label) f.section = section;
    });
  };
  whoseBoxes();
  }
""".replace("/*PEOPLE*/", PEOPLE).replace("/*SURE*/", SURE).replace("/*FILLER*/", FILLER).replace(
    "/*NUMBERED*/", NUMBERED)

# A job's or school's row known by the box only one of each row has (ENTRIES_JS, add_entries, and the form reader's rows):
# Phenom's rows have no numbered heading, and their remove buttons read "-" or "Delete" (Michaels, Five Below and the
# Venetian, live Dec 23: none or half counted, and a row added on every pass). Whole labels alone, star and colon dropped
# (never a relative's "Job Title (If you selected No above, please enter N/A here)"), never under a section about
# references, relatives, gaps, volunteering or the military.
ROW_WORDS_JS = r"""
  const ROW_TITLE = /^(?:(?:your|most recent|previous|past|last|name of) )*(?:(?:job|position|role)(?: ?\/ ?| ))?(?:title|position|role)(?:(?: ?\/ ?| or )(?:title|position|role))?(?: (?:name|held))?$/i;
  const ROW_EMPLOYER = /^(?:(?:your|most recent|previous|past|last|name of(?: the)?) )*(?:company|employer|organi[sz]ation)(?:(?: ?\/ ?| or )(?:company|employer|organi[sz]ation))?(?: name)?$/i;
  // (a job's title may be a list to pick from; a bare "Title" or "Role" in one is the person's Mr or Ms)
  const ROW_LISTED_TITLE = (t) => ROW_TITLE.test(t) && /\b(?:job|position)\b/i.test(t);
  // a box that asks who a reference, a contact or a relative is: its row is that person's, never a job's
  const ROW_A_PERSONS = /^(?:contact|reference|relative)(?:['\u2019]?s)?(?: (?:full )?name)?$|\b(?:reference|relative)\b.*\bname\b|\brelationship\b/i;
  const ROW_SCHOOL = /^(?:(?:name of(?: the)?|educational) )*(?:school|university|college|institution)(?:(?: ?\/ ?| or )(?:school|university|college|institution))*(?: name| attended)*$/i;
  // a heading of a list of people, by its whole words ("Previous supervisors"): never the title of a job ("Store Manager")
  const ROW_PEOPLE = /^(?:(?:your|my|previous|former|past|current|direct|business|professional|work|personal|other) )*(?:supervisors|managers|colleagues|co-?workers|contacts|recommend(?:ations|ers)|people)(?: (?:who|we|you)\b.*)?(?: \d+)?$/i;
  const ROW_NOT = /\b(?:references?|referee|relatives?|gaps?|unemploy\w*|volunteer\w*|military|emergency)\b/i;
  const rowBare = (t) => (t || '').replace(/\s+/g, ' ').replace(/\(required\)/ig, ' ')
    .replace(/^[\s*:]+|[\s*:]+$/g, '').replace(/\s+/g, ' ').trim();
  const camelSpaced = (t) => (t || '').replace(/([a-z])([A-Z])/g, '$1 $2');  // ("experienceGaps" says "gaps")
  // A section about something else than jobs or schools, by its headings' words. What stands in brackets is a note
  // ("(including military service)"), and a heading that names work experience, employment history or education is
  // theirs whatever else it names ("Education and Certifications"); gaps in employment never are
  const ROW_GAPS = /\bgaps? in\b|\bemployment gaps?\b/i;
  const ROW_PHRASE = /(?<!\b(?:volunteer|military|reference) )\b(?:work experience|employment history|work history|professional experience|education)\b/i;
  const unbracketed = (t) => (t || '').replace(/\([^)]*\)/g, ' ');
  // what a section may be about beside jobs or schools
  const ADD_NOT = /\b(?:references?|referee|relatives?|gaps?|unemploy\w*|volunteer\w*|military|emergency|languages?|certifi\w*|licen[cs]\w*|skills?|websites?|social|awards?|publications?)\b/i;
  // A heading of several things ("Employment and Military History", "Experience & Skills") names the kind where one of
  // them is the person's experience or employment and nothing else ("Volunteer Experience" and "Employment References"
  // aren't)
  const ROW_ITS_OWN = /^(?:(?:your|my|previous|prior|past|relevant|related|recent|current|professional|work|job|paid|employment) )*(?:experience|employment|(?:work|job) history)\b/i;
  const rowNames = (t) => ROW_PHRASE.test(t) || t.split(/[,;:&\/|+]|\s[-\u2013\u2014]\s|\b(?:and|or|including|plus)\b/i)
    .map((s) => s.replace(/\s+/g, ' ').trim()).some((s) => ROW_ITS_OWN.test(s) && !ADD_NOT.test(s));
  const rowExcluded = (said) => {
    const t = unbracketed(said);
    return ROW_GAPS.test(t) || (ROW_NOT.test(t) && !rowNames(t));
  };
  // A line under a section's heading that only says what to put there ("Include any volunteer or military work"), drawn
  // as a heading: what it names isn't the section's (never one that asks for references, relatives or gaps)
  const rowNote = (t) => /^(?:please|include|list|tell|enter|provide|describe|start|do not|don['\u2019]t|only|note|if)\b/i.test((t || '').trim())
    && !/\b(?:referen\w*|referee|relatives?|gaps?|unemploy\w*|emergency)\b/i.test(t);
  // What a row (`n`) stands under, whether or not the page draws it as a heading: the title on top of the row itself, and
  // the last title before it (a heading, a legend, a line in bold) with the lines between the two. Never what stands in
  // another row (`rows`), a box's label or a button
  const ROW_HEADS = 'h1, h2, h3, h4, h5, h6, legend, [role="heading"], b, strong';
  const ROW_HOLDS = 'input:not([type="hidden"]), select, textarea, button, [role="combobox"], [role="button"]';
  let rowLines = null;
  const rowOver = (n, rows) => {
    const shown = (e) => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
    const said = (e) => (e.innerText || e.textContent || '').replace(/\s+/g, ' ').trim();
    rowLines = rowLines || [...document.querySelectorAll(ROW_HEADS + ', p, div, span, li, td')].filter((e) =>
      (e.matches(ROW_HEADS) || [...e.childNodes].some((c) => c.nodeType === 3 && c.textContent.trim()))
      && !e.closest('label, button, a, [role="button"]') && !e.querySelector(ROW_HOLDS) && shown(e))
      .map((e) => [e, said(e)]).filter(([, t]) => t.length > 2 && t.length <= 160);
    const precedes = (a, b) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
    const box = n.querySelector(ROW_HOLDS);
    const out = rowLines.filter(([e]) => e.matches(ROW_HEADS) && n.contains(e) && box && precedes(e, box)).map(([, t]) => t);
    for (const [e, t] of rowLines.filter(([e]) => precedes(e, n) && !n.contains(e) && !e.contains(n)
        && !rows.some((r) => r !== n && r.contains(e))).reverse()) {
      if (rowNote(t)) continue;
      out.push(t);
      if (e.matches(ROW_HEADS)) break;
    }
    return out;
  };
  const rowOthers = (n, rows) => rowOver(n, rows).some((t) => rowExcluded(camelSpaced(t)));
"""

# A box's name as the form reader would give it: its label, else what names it, else the words just before it, else
# its placeholder (ENTRIES_JS and ADDED_ROW_JS read rows drawn with no <label> at all)
BOX_NAME_JS = r"""
  const ROW_CONTROLS = 'input:not([type="hidden"]), select, textarea, button, [role="combobox"]';
  const boxName = (b) => {
    const said = (el) => (el ? (el.innerText || el.textContent || '') : '').replace(/\s+/g, ' ').trim();
    const own = b.labels && b.labels.length ? said(b.labels[0]) : '';
    const by = (b.getAttribute('aria-labelledby') || '').split(/\s+/).map((i) => i && document.getElementById(i))
      .filter(Boolean).map(said).join(' ');
    const al = (b.getAttribute('aria-label') || '').replace(/<\/?[a-z][^<>]*>/gi, ' ').trim();  // (a star written as HTML)
    if (own || by || al) return rowBare(own || by || al);
    for (let n = b, d = 0; n && n !== document.body && d < 3; n = n.parentElement, d++) {
      let prev = n.previousSibling;
      while (prev && (prev.nodeType === 8 || prev.nodeType === 3 && !prev.textContent.trim())) prev = prev.previousSibling;
      if (prev && prev.nodeType === 1 && (prev.matches(ROW_CONTROLS) || prev.querySelector(ROW_CONTROLS))) break;
      const words = prev ? (prev.nodeType === 3 ? prev.textContent : said(prev)).replace(/\s+/g, ' ').trim() : '';
      if (words && words.length <= 60) return rowBare(words);
      if (n.parentElement && n.parentElement.querySelectorAll(ROW_CONTROLS).length > 1) break;
    }
    return rowBare(b.getAttribute('placeholder') || b.getAttribute('title') || '');
  };
"""

# What step of an application a page is on, as a person would tell it (stepOf): its address (its path, and a route in its
# fragment), its headings, its boxes with whether each holds something, and its words, by their letters alone. And
# whether another step is there now (anotherStep: `was` and `now`, two of those): another address or heading, a box or a
# question it hadn't, every box gone or most of them emptied, more than a few words more, or most of its words gone. A
# box taken away, a spinner, a tooltip, a count or a line the page says beside itself (role="status") is the same step.
# Put into EXTRACT_JS and _AS_IT_WAS_JS
STEP_JS = r"""
  const stepOf = () => {
    const letters = (s) => String(s || '').toLowerCase().replace(/[^\p{L}]+/gu, ' ').trim();
    const ASIDE = 'script, style, noscript, template, select, option, textarea, button, [role="button"], [role="tooltip"], '
      + '[role="status"], [role="alert"], [role="listbox"], [role="menu"], [role="progressbar"], [aria-live]:not([aria-live="off"])';
    const heads = new Set(), boxes = {}, lines = new Set(), seen = new Map();
    const shown = (el) => {
      if (!seen.has(el)) seen.set(el, !el.checkVisibility || el.checkVisibility({ visibilityProperty: true }));
      return seen.get(el);
    };
    const read = (root) => {
      for (const el of root.querySelectorAll('h1, h2, h3, h4, legend, [role="heading"]')) {
        const said = letters(el.innerText);
        if (said && shown(el) && !el.closest(ASIDE)) heads.add(said);
      }
      for (const el of root.querySelectorAll('input, select, textarea, [role="combobox"], [role="textbox"], [contenteditable="true"]')) {
        if (/^(?:hidden|submit|button|image|reset|search)$/i.test(el.type || '') || el.closest('[role="listbox"], [role="menu"], [role="search"]')) continue;
        const label = (el.labels && el.labels[0]) || el.closest('label');
        if (!shown(el) && !(label && shown(label))) continue;
        const by = (el.getAttribute('aria-labelledby') || '').split(/\s+/).map((i) => i && el.getRootNode().getElementById
          && el.getRootNode().getElementById(i)).filter(Boolean).map((n) => n.textContent).join(' ');
        const own = label ? [...label.childNodes].filter((n) => !(n.matches && n.matches('select, textarea, input'))).map((n) => n.textContent).join(' ') : '';
        const named = (el.type || el.tagName).toLowerCase() + ' '
          + letters(own || by || el.getAttribute('aria-label') || el.placeholder || el.name).slice(0, 200);
        const ticks = /^(?:checkbox|radio)$/i.test(el.type || '');
        boxes[named] = !!boxes[named] || (el.type === 'file' ? false : ticks ? el.checked : !!String(el.value || '').trim());
      }
      const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      for (let n = walk.nextNode(); n && lines.size < 4000; n = walk.nextNode()) {
        const said = letters(n.data);
        if (said && n.parentElement && shown(n.parentElement) && !n.parentElement.closest(ASIDE)) lines.add(said + (/\?\s*\*?\s*$/.test(n.data) ? ' ?' : ''));
      }
      for (const el of root.querySelectorAll('*')) if (el.shadowRoot) read(el.shadowRoot);
    };
    if (document.body) read(document);
    return { at: location.pathname.replace(/\/+$/, '') + (/^#!?\//.test(location.hash) ? location.hash.split('?')[0] : ''),
      heads: [...heads], boxes, lines: [...lines] };
  };
  const anotherStep = (was, now) => {
    if (was.at !== now.at || now.heads.some((h) => !was.heads.includes(h))) return true;
    const had = Object.keys(was.boxes), has = Object.keys(now.boxes), held = had.filter((b) => was.boxes[b]);
    if (has.some((b) => !(b in was.boxes)) || had.length && !has.length) return true;
    if (held.length && 2 * held.filter((b) => !now.boxes[b]).length > held.length) return true;
    const words = (l) => l.reduce((n, s) => n + s.split(' ').length, 0);
    const before = new Set(was.lines), after = new Set(now.lines), more = now.lines.filter((l) => !before.has(l));
    return more.some((l) => l.endsWith(' ?')) || words(more) > 12
      || words(was.lines) > 12 && 2 * words(was.lines.filter((l) => !after.has(l))) > words(was.lines);
  };
"""

# The delete that is plainly one skill row's own, or null: the nearest one round its "Type" list, alone there, in a part
# of the page that holds that row's name box, no other field, and no words but its boxes' own (a saved row drawn as
# words beside it would be another's). Never a button that sends a form, or a link that goes somewhere
ROWDEL_JS = r"""
  const rowDelete = (type, name) => {
    const isDel = (b) => b.getClientRects().length && !b.disabled && b.getAttribute('aria-disabled') !== 'true'
      && /^\s*delete\s+skills?\s*\/\s*certifications?\s*$/i.test(b.textContent || '')
      && !(b.matches('button') && b.type !== 'button')
      && !(b.matches('a') && !/^(#|javascript:|$)/i.test(b.getAttribute('href') || ''));
    for (let n = type.parentElement; n && n !== document.body; n = n.parentElement) {
      const dels = [...n.querySelectorAll('a, button, [role="button"]')].filter(isDel);
      if (!dels.length) continue;
      if (dels.length !== 1 || !n.contains(name)) return null;
      if ([...n.querySelectorAll('input:not([type="hidden"]), select, textarea')].some((x) => x !== type && x !== name)) {
        return null;
      }
      const walk = document.createTreeWalker(n, NodeFilter.SHOW_TEXT);
      for (let t = walk.nextNode(); t; t = walk.nextNode()) {
        const p = t.parentElement;
        if (/[\p{L}\p{N}]/u.test(t.textContent) && p.getClientRects().length && !dels[0].contains(p)
            && !p.closest('label, select, [role="alert"], [aria-live], script, style')) return null;
      }
      return dels[0];
    }
    return null;
  };
"""

# Boxes that one answer's key can't tell apart (the same section, label and sub-label: a skills table's "Type*" in every
# row) are marked `twin`, and each gets `row_text`: its own row's words, never its place. A box's row is the largest
# block round it that holds no other of them, and the rows must ask the same things, or no text is taken: the first
# name typed into another text box there, else the words that stand in it. Rows whose words are alike get none
TWINS_JS = r"""
  if (!PHENOM) {
    // A skills and certifications table's "Type" (Cornerstone's) is about the skill typed in its own row, one row or
    // many: `skill_row` names it, so the card asks about that skill, and the answer is that row's alone
    const skillBox = (o) => o.kind === 'text' && /^skill\s*\/\s*certification\s*\*?$/i.test(clean(o.label))
      && fieldEls.get(o);
    const types = fields.filter((f) => f.kind === 'select' && fieldEls.get(f) && /^type\s*\*?$/i.test(clean(f.label))
      && (f.options || []).some((o) => /certification\s*\/\s*license/i.test(o)));
    const skills = types.map((f) => {
      let n = fieldEls.get(f);
      while (n.parentElement && n.parentElement !== document.body
             && !types.some((o) => o !== f && n.parentElement.contains(fieldEls.get(o)))) n = n.parentElement;
      const named = fields.filter((o) => skillBox(o) && n.contains(fieldEls.get(o)));
      const skill = named.length === 1 ? [...clean(named[0].value)].slice(0, 80).join('') : '';
      return /\p{L}/u.test(skill) ? { f, skill, box: named[0] } : null;
    }).filter(Boolean);
    // (its row's words, for the answer's key: the skill, and the numbers of the characters a key drops (norm), or "C"
    // and "C#", or two names in Chinese, would be one)
    const skillWords = (skill) => {
      const lost = [...skill].filter((c) => !/[a-z0-9+\s]/i.test(c)).map((c) => 'u' + c.codePointAt(0).toString(16));
      return lost.length ? `${skill} ${lost.join('')}` : skill;
    };
    const oneRow = new Map(skills.filter((s) => skills.filter((o) => o.skill === s.skill).length === 1)
      .map((s) => [s.f, skillWords(s.skill)]));
    const keyOf = (f) => [f.section, f.label, f.sublabel].map((s) => String(s || '').toLowerCase()
      .replace(/&/g, ' and ').replace(/[^a-z0-9+]+/g, ' ')).join(' ').replace(/\s+/g, ' ').trim();
    const same = new Map();
    for (const f of fields) {
      if (f.kind === 'password' || f.kind === 'file' || !fieldEls.get(f)) continue;
      const k = keyOf(f);
      same.set(k, (same.get(k) || []).concat(f));
    }
    const ownWords = (row) => {
      const walk = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
      const out = [];
      for (let t = walk.nextNode(); t; t = walk.nextNode()) {
        const p = t.parentElement, said = clean(t.textContent);
        if (!/\p{L}{2}/u.test(said) || !visible(p) || p.closest('label, legend, select, option, button, textarea, '
            + '[role="button"], [role="combobox"], [role="listbox"], [role="option"], [role="spinbutton"], '
            + '[role="alert"], [aria-live], script, style')) continue;
        out.push(said);
      }
      return clean(out.join(' '));
    };
    for (const twins of same.values()) {
      if (twins.length < 2) continue;
      const rows = twins.map((f) => {
        let n = fieldEls.get(f);
        while (n.parentElement && n.parentElement !== document.body
               && !twins.some((o) => o !== f && n.parentElement.contains(fieldEls.get(o)))) n = n.parentElement;
        return n;
      });
      const inside = rows.map((n) => fields.filter((o) => fieldEls.get(o) && n.contains(fieldEls.get(o))));
      const shapes = inside.map((fs) => fs.map(keyOf).sort().join('|'));
      const alike = shapes.every((s) => s === shapes[0]);
      const texts = twins.map((f, i) => {
        if (oneRow.has(f)) return oneRow.get(f);  // (its skill names it, whatever else its row or another's asks)
        if (!alike) return '';
        // (nothing typed in a row that asks for a secret: whatever its other box is called, it may be the answer)
        const secret = inside[i].some((o) => o.id_number || fieldEls.get(o).hasAttribute('data-ja-secret')
          || /\b((security|secret) (questions?|answers?)|answers?|secret|pin|pass ?(word|code|phrase)s?|(access|verification) code|maiden)\b/i
            .test(`${o.label || ''} ${o.section || ''}`));
        const named = !secret && inside[i].find((o) => o !== f && (o.kind === 'text' || o.kind === 'textarea') && !o.date
          && !o.numeric
          && keyOf(o) !== keyOf(f) && /\p{L}/u.test(o.value || ''));
        return [...clean(named ? named.value : ownWords(rows[i]))].slice(0, 80).join('');
      });
      twins.forEach((f, i) => {
        f.twin = true;
        if (texts[i] && texts.filter((t) => t === texts[i]).length === 1) f.row_text = texts[i];
      });
    }
    const csod = /(^|\.)csod\.com$/i.test(location.hostname);
    for (const { f, skill, box } of skills) {
      Object.assign(f, { skill_row: skill, skill_box: box.id });
      if (!f.twin) Object.assign(f, { twin: true, row_text: skillWords(skill) });
      if (csod) f.site_adds = true;  // (Cornerstone adds such rows itself, from the resume)
      // (the card may offer to take the row out: only Cornerstone's, its Type empty, its delete plainly its own)
      if (csod && fieldEls.get(f).value === '' && oneRow.has(f)
          && rowDelete(fieldEls.get(f), fieldEls.get(box))) f.take_out = true;
    }
  }
"""

EXTRACT_JS = r"""
(prefix) => {
  const W = window;
  /*STEP*/
  /*ROWDEL*/
  /*PHENOM*/
  /*PHFF*/
  W.__jaCounter = W.__jaCounter || 0;
  // Letters of this page load's own: an id read on one page (or tab) never names a box on
  // the next, where the count starts again. Letters only, so it can't read as a frame's "f2-".
  W.__jaDoc = W.__jaDoc || Array.from({ length: 3 }, () => String.fromCharCode(97 + Math.floor(Math.random() * 26))).join('');
  const newId = () => prefix + W.__jaDoc + (++W.__jaCounter);
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const txt = (el) => clean(el ? (el.innerText || el.textContent || '') : '');
  // what a jQuery UI multiselect has ticked: its hidden select's choices, and those its widget lists under its button
  // ("<id>-button_selection-list"), each read as the choice it names (a widget may keep only its own list: the review)
  const multiTicked = (button, select) => {
    const names = Array.from(select.options).map((o) => clean(o.text)).filter(Boolean);
    const ticked = Array.from(select.selectedOptions).map((o) => clean(o.text)).filter(Boolean);
    const list = document.getElementById(button.id + '_selection-list');
    for (const li of list ? list.querySelectorAll('li') : []) {
      const said = clean(li.textContent);
      const named = names.filter((n) => said === n || said.includes(n)).sort((a, b) => b.length - a.length)[0];
      if (named && !ticked.includes(named)) ticked.push(named);
    }
    return ticked;
  };
  // BrassRing's search box for "check each applicable box" (Edward Jones' second race question, run 88): an input that
  // names the hidden select it stands for in its "select" attribute. What's ticked shows as pills in the ".selectionList"
  // after its box, each with a Remove button, and may never reach the select
  const standsFor = (el) => {
    const s = el.tagName === 'INPUT' && el.getAttribute('select') ? document.getElementById(el.getAttribute('select')) : null;
    return s && s.tagName === 'SELECT' ? s : null;
  };
  const searchTicked = (el, select) => {
    const ticked = Array.from(select.selectedOptions).filter((o) => o.value !== '').map((o) => clean(o.text)).filter(Boolean);
    let list = el.id ? document.getElementById(el.id + '_selection-list') : null;
    for (let s = el.parentElement && el.parentElement.nextElementSibling; s && !list; s = s.nextElementSibling) {
      if (s.classList.contains('selectionList')) list = s;
    }
    for (const li of list ? list.querySelectorAll('li') : []) {
      const copy = li.cloneNode(true);
      copy.querySelectorAll('button, .screenReaderText').forEach((x) => x.remove());
      const said = clean(copy.textContent);
      if (said && !ticked.includes(said)) ticked.push(said);
    }
    return ticked;
  };
  // Oracle's cx-multi-select (Recruiting Cloud's "select all that apply" question, MSTS' run 144): an input whose ticked
  // choices show as pills under its box, beside its container; the input holds only words typed to search. null for
  // any other box
  const cxTicked = (el) => {
    const box = el.tagName === 'INPUT' ? el.closest('.cx-multi-select-container') : null;
    if (!box || !box.parentElement) return null;
    return Array.from(box.parentElement.querySelectorAll(':scope > .cx-multi-select-pill__values '
      + '.cx-multi-select-pill__value-text')).map(txt).filter(Boolean);
  };
  const byId = (id) => (id ? document.getElementById(id) : null);
  // a wrapper folded shut (height or width 0, its overflow hidden: an accordion closed) hides what's in it, though
  // each box keeps its own size (the review of Oct 15); read once a wrapper per look
  const folded = new Map();
  const foldedShut = (n) => {
    if (!folded.has(n)) {
      const s = getComputedStyle(n);
      const r = n.getBoundingClientRect();
      folded.set(n, /hidden|clip/.test(`${s.overflowX} ${s.overflowY}`) && (r.height < 1 || r.width < 1));
    }
    return folded.get(n);
  };
  // (on top of the page, drawn wherever its wrappers are: a fixed box, a modal dialog, an open popover)
  const onTop = (n, st) => {
    if (st.position === 'fixed') return true;
    try { return n.matches(':modal, :popover-open'); } catch (e) { return false; }
  };
  const visible = (el) => {
    if (!el || !el.getClientRects().length) return false;
    const s = getComputedStyle(el);
    if (s.visibility === 'hidden' || s.display === 'none') return false;
    // a wrapper folded shut hides what's in its flow; not a box fixed or on the top layer (a Quick Apply dialog in an
    // overflow-hidden host of no height), nor one placed absolutely against a wrapper outside the folded one (the
    // review of 0.3.188)
    if (onTop(el, s)) return true;
    let abs = s.position === 'absolute';
    for (let n = el.parentElement, d = 0; n && d < 8 && n !== document.body; n = n.parentElement, d++) {
      const ns = getComputedStyle(n), positioned = ns.position !== 'static';
      if ((!abs || positioned) && foldedShut(n)) return false;
      if (onTop(n, ns)) return true;
      if (positioned) abs = ns.position === 'absolute';
    }
    return true;
  };
  const labelEl = (el) => {
    if (el.labels && el.labels.length) return el.labels[0];
    if (el.id) {
      const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (l) return l;
    }
    return el.closest('label');
  };
  // Text before a control with no label of its own. Text before another control is that
  // control's label: an unlabelled phone extension box isn't "Phone Number *". A long text
  // is passed over, unless only a row's number comes before it: Phoenix Children's
  // qualifications are a table of rows "5. | <the requirement> | Yes / No", and a long
  // requirement's question was "5.".
  const CONTROL = 'input:not([type="hidden"]), select, textarea';
  const ROW_NUMBER = /^\(?\d{1,3}[.):]?$/;
  const preceding = (el) => {
    let node = el;
    for (let depth = 0; depth < 4 && node; depth++) {
      let sib = node.previousElementSibling, long = '';
      while (sib) {
        if (sib.matches(CONTROL) || sib.querySelector(CONTROL)) return '';
        const t = txt(sib);
        if (t && long && ROW_NUMBER.test(t)) return long;
        if (t && t.length < 300) return t;
        if (t && !long) long = t.slice(0, 297).replace(/\s+\S*$/, '') + '\u2026';
        sib = sib.previousElementSibling;
      }
      node = node.parentElement;
    }
    return '';
  };
  const labelledBy = (el) => {
    const ids = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter((i) => i && i !== el.id);
    return clean(ids.map((i) => txt(byId(i))).join(' '));
  };
  // A file box's words that say nothing of what it takes ("Attach"); and a drop zone's, "Drop files here or Select
  // files" (Workday's, live run 144)
  const GENERIC_FILE = new RegExp('^(attach|upload|choose (a )?file|browse|select files?|add (a )?file|'
    + '((drag (and|&) )?drop (your )?files? here)( or (select|browse|choose|upload) (your )?files?)?|or|enter manually)$', 'i');
  const labelFor = (el) => {
    const ff = el.closest('[data-automation-id^="formField"]');
    if (ff) {
      const l = ff.querySelector('label, legend');
      if (l && txt(l)) return txt(l);
    }
    const l = labelEl(el);
    if (l && txt(l)) return txt(l);
    const lb = labelledBy(el);
    if (lb) return lb;
    // (a site may write its star as HTML in the name, Linde's salary box "...?<a style=...>*</a>": the tags out, the
    // star left for isRequired and nothing of the markup shown to the person)
    const al = (el.getAttribute('aria-label') || '').replace(/<\/?[a-z][^<>]*>/gi, ' ');
    const said = clean(al);
    // a name cut at the site's own unescaped quote ends inside a bracket (Qorvo's SuccessFactors, "... lawful permanent
    // resident ("): the whole of it, where one label shown in the same row begins with those very words
    if (said && said.split('(').length > said.split(')').length) {
      const row = el.closest('tr');
      const whole = !row ? [] : [...row.querySelectorAll('label')]
        .filter((n) => visible(n) && txt(n).length > said.length && txt(n).startsWith(said));
      if (whole.length === 1) return txt(whole[0]);
    }
    if (said) return said;
    if (el.placeholder) return clean(el.placeholder);
    if (el.title) return clean(el.title);
    // a file box inside an upload widget labelled for it: Workday's questionnaire, its "...-FileUpload" wrapper
    // labelled by the question's own rich text ("Please upload your Letter of Application/Cover Letter."), not the drop
    // zone's words before the box (CSN's, NSU's and UNLV's, live run 144). Only a wrapper that holds this box and no
    // other, and only where the words before the box say nothing of their own: never a group's, a section's or a
    // tab's label over several boxes ("Resume and Cover Letter" over a resume's box and a cover letter's: the review)
    const before = preceding(el);
    if (el.type === 'file' && (!before || GENERIC_FILE.test(before))) {
      for (let up = el.parentElement, i = 0; up && i < 3; up = up.parentElement, i++) {
        if (up.matches('form, fieldset, section, [role="group"], [role="radiogroup"], [role="region"], '
                       + '[role="dialog"], [role="tabpanel"]')) break;
        if ([...up.querySelectorAll(CONTROL)].some((c) => c !== el)) break;
        if (up.hasAttribute('aria-labelledby')) {
          const t = labelledBy(up);
          if (t) return t;
          break;
        }
      }
    }
    return before || el.name || '';
  };
  // The <label for="id"> of a container (a div, never a control) that holds the choices of one question
  const containerLabel = (n) => {
    if (!n.id || n.matches(CONTROL + ', button')) return null;
    const l = document.querySelector('label[for="' + CSS.escape(n.id) + '"]');
    return l && txt(l) && !l.contains(n) ? l : null;
  };
  // (the containers taken as a group for their label alone: any other group keeps its legend or its name first)
  const byLabel = new WeakSet();
  // The question of choices nothing else names (SCREEN SPE USA's on ApplicantStack, live, Dec 24 2026: ten starred
  // questions, each in the cell before its choices' own table, read with no name, and the application called ready with
  // all ten empty; a Lever card's, a level past what preceding() climbs): every word drawn before the first choice in
  // the smallest block around them that has any and holds no other box. All of them, never a piece ("not" in a tag of
  // its own turns a question round; whose question it is may stand in the line before it), and none where they're too
  // many to be a question's, or the choice is a lone one (an agreement's): the person's to read
  const WORDS_BEFORE = 2000;
  const wordsBefore = (members, options) => {
    if (members.length < 2) return '';
    const said = new Set(options.map((o) => clean(o).toLowerCase()));
    let all = members[0].parentElement;
    while (all && !members.every((m) => all.contains(m))) all = all.parentElement;
    // (the choices' own list may end in the box its last one opens: Lever's Pronouns, "Custom" and the box for it)
    const last = members[members.length - 1];
    const own = !all || !all.matches('ul, ol') ? []
      : [...all.querySelectorAll(CONTROL)].filter((c) => last.compareDocumentPosition(c) & 4);
    for (let up = 0; all && up < 10 && !all.matches('body, html, form, main, [role="dialog"]'); all = all.parentElement, up++) {
      if ([...all.querySelectorAll(CONTROL)].some((c) => !members.includes(c) && !own.includes(c))) return '';
      const words = [], walk = document.createTreeWalker(all, NodeFilter.SHOW_TEXT);
      for (let n = walk.nextNode(); n && !(members[0].compareDocumentPosition(n) & 4); n = walk.nextNode()) {
        if (clean(n.data) && n.parentElement && !n.parentElement.closest('script, style') && visible(n.parentElement)) words.push(n.data);
      }
      const t = clean(words.join(' ')).replace(/^\(?\d{1,3}[.):]\s+/, '');
      if (!/[a-z\u00c0-\uffff]/i.test(t) || said.has(t.toLowerCase())) continue;
      // (a grid's own headings, "Yes No", ask nothing)
      if (t.length > WORDS_BEFORE || /^(?:(?:yes|no|n\/a|true|false)\W*)+$/i.test(t)) return '';
      return t;
    }
    return '';
  };
  const groupQuestion = (container, first) => {
    if (container) {
      const own = byLabel.has(container) ? containerLabel(container) : null;
      if (own) return txt(own);
      const ff = container.closest('[data-automation-id^="formField"]');
      if (ff) {
        const l = ff.querySelector('label, legend');
        if (l && txt(l) && !l.contains(first)) return txt(l);
      }
      const legend = container.querySelector(':scope > legend');
      if (legend && txt(legend)) return txt(legend);
      const lb = labelledBy(container);
      if (lb) return lb;
      const al = container.getAttribute('aria-label');
      if (al) return clean(al);
      // a question written inside the group as a paragraph of its own, just before its choices, not a legend (the
      // review of Oct 15: it read as ""): walked back from the child holding the first choice, stopping at another
      // question's boxes (one fieldset holding several questions: each its own, the review of 0.3.188), past a choice's
      // own label and anything not drawn (a hidden "This field is required")
      let holder = first;
      while (holder.parentElement && holder.parentElement !== container) holder = holder.parentElement;
      let inner = '';
      for (let sib = holder.parentElement === container ? holder.previousElementSibling : null; sib;
           sib = sib.previousElementSibling) {
        if (sib.matches(CONTROL) || sib.querySelector(CONTROL)) break;
        if ((sib.matches('label') && sib.htmlFor) || !visible(sib)) continue;
        const t = txt(sib);
        if (t && t.length < 300) { inner = t; break; }
      }
      // (words before the group outside it are its question unless none: a hint inside it, "Select one", isn't, the
      // review of 0.3.188; a question inside it, ending "?" or ":", is)
      const before = preceding(container);
      if (inner && (!before || /[?:]\s*\*?$/.test(inner))) return inner;
      return before;
    }
    return preceding(first);
  };
  // A class that says its box is required ("required", "form-group required", "field--mandatory"); never "not-required",
  // "optional", a word it's only part of ("requiredFieldsNote"), nor a framework's record of its validators: AngularJS
  // puts "ng-valid-required" on every box with an ng-required, false or not, and on its ng-form (the review)
  const REQUIRED_CLASS = /(?:^|[_-])(?:required|mandatory)(?:$|[_-])/i;
  const NOT_REQUIRED_CLASS = /(?:not|non)[-_]?required|optional/i;
  const requiredClass = (n) => {
    const c = n && typeof n.className === 'string' ? n.className : '';
    return !NOT_REQUIRED_CLASS.test(c) && c.split(/\s+/).some((t) => REQUIRED_CLASS.test(t)
      && !/valid|^ng-|pristine|dirty|touched/i.test(t));
  };
  // The wrappers around a box (or a group's container) that hold no other question's box, nearest first, three at most:
  // what they say of being required is the box's own
  const ownWrappers = (el) => {
    const out = [];
    for (let n = el.parentElement, d = 0; n && d < 3 && n !== document.body; n = n.parentElement, d++) {
      if ([...n.querySelectorAll(CHOICE)].some((x) => x !== el && !el.contains(x))) break;
      out.push(n);
    }
    return out;
  };
  // Paycom's question about texts (Ebara's and Konami's, live check of Dec 23): its star stands after the question's own
  // words, just before the choices' wrapper (named by the radios' name), though its group says aria-required="false" and
  // its legend is empty. Only this shape, a question ending in a lone star right before that wrapper.
  const starAfterQuestion = (container, first) => {
    if (!container || container.getAttribute('aria-required') !== 'false' || !first.name) return false;
    const wrap = container.closest(`[id="${CSS.escape(first.name)}"]`);
    if (!wrap) return false;
    let said = '';
    for (let n = wrap.previousElementSibling, k = 0; n && k < 4; n = n.previousElementSibling) {
      if (n.matches('style, script') || !clean(n.textContent || '')) continue;
      if (n.querySelector(CHOICE) || n.matches(CHOICE)) return false;
      said = clean(n.textContent || '') + ' ' + said;
      k++;
      if (said.includes('?')) break;
    }
    return /\?.*[\s.]\*\s*$/.test(said);
  };
  // A mark that is a star and nothing else, never one a note about stars stands beside ("* Required fields")
  const STAR_ALONE = /^\s*[*✱＊∗]+\s*$/;
  const starMark = (m) => STAR_ALONE.test(m.textContent || '') && visible(m)
    && !NOT_REQUIRED_CLASS.test(typeof m.className === 'string' ? m.className : '')
    && !/required|mandatory|indicates?|denotes?/i.test((m.parentElement && m.parentElement.textContent) || '');
  // Whether that star in wrapper n is this box's own: one star, no words after it but the box's own label (a footnote's,
  // a legend's), none in a choice's label, and nothing in n that may be another's (a button, a list, a heading) but
  // SuccessFactors' arrow of this very list. Where it can't be told, it isn't: the box is read as if no star stood there
  const ownStar = (n, m, el, label) => {
    if (/optional/i.test(label || '')) return false;
    const stars = (x) => ((x.textContent || '').match(/[*✱＊∗]/g) || []).length;
    const words = (t) => /[\p{L}\p{N}]/u.test(t || '');
    if (stars(m) !== 1 || stars(m.parentElement) !== 1) return false;
    const choice = m.closest('label');
    if (choice && choice.control && /^(checkbox|radio)$/.test(choice.control.type)) return false;
    const theList = (x) => {
      const list = x.closest('.sfCascadingPicklist, .paginatedPicklistContainer');
      return !!list && list.contains(el);
    };
    if ([...n.querySelectorAll('button, [aria-haspopup], h1, h2, h3, h4, h5, h6')]
      .some((x) => x !== el && !el.contains(x) && !x.contains(el) && !theList(x))) return false;
    // (a star alone in wrappers of its own is read by what follows those: a legend split in two)
    let node = m;
    while (node.parentElement !== n && !node.parentElement.contains(el) && !words(node.parentElement.textContent)) {
      node = node.parentElement;
    }
    if (node !== m && /required|mandatory|indicates?|denotes?/i.test(node.parentElement.textContent || '')
        && !node.parentElement.contains(el)) return false;
    for (let after = node.nextSibling; after; after = after.nextSibling) {
      const one = after.nodeType === 1;
      if (one && (after === el || after.contains(el) || !visible(after))) continue;
      const t = clean(after.textContent || '');
      if (after.nodeType === 8 || !words(t) || (label && clean(label).includes(t))) continue;
      const own = !one ? null : after.matches('label') ? after : after.querySelector('label');
      if (!own || (own.control && own.control !== el)) return false;
    }
    return true;
  };
  const isRequired = (el, label) => {
    // (and SAP's Gigya screen sets: data-required, their star a label of its own beside the question's, Edwards
    // Vacuum's "Make my profile visible to:", run 61)
    if (el.required || el.getAttribute('aria-required') === 'true' || el.getAttribute('data-required') === 'true') return true;
    // "First Name *", "* First Name", "Email * (work)", Lever's "Full name ✱"; not "* indicates a required field" (that
    // alone: a question that asks the person to "indicate" their salary has a star of its own, Linde's)
    const legend = /[*✱＊∗]\s*(?:[)\]:=-]\s*)?(?:indicates?|denotes?)\b|\b(?:indicates?|denotes?)\b[^.?!]{0,30}\b(?:required|mandatory)\b|required fields?/i;
    if ((/[*✱＊∗]/.test(label || '') && !legend.test(label))
        || /\(required\)/i.test(label || '')) return true;
    // the box's own label drawn required by its class (its star drawn by CSS: "<label class="required">")
    const own = labelEl(el);
    if (own && own !== el && requiredClass(own)) return true;
    // a wrapper of the box's own that says so (the owner's note 48, Oct 20: "Ready to submit" with required boxes still
    // empty): aria-required on the group or field around it, its class, or a marker in it beside the box ("<span
    // class="required">*</span>" outside the label, an <abbr title="required">)
    // (a list drawn in wrappers of its own, SuccessFactors' cascading pick list: its mark is looked for from around
    // the whole of it)
    let whole = null;
    for (let n = el.parentElement; n; n = n.parentElement) {
      if (n.matches('.sfCascadingPicklist, .paginatedPicklistContainer')) whole = n;
    }
    for (const n of [...ownWrappers(el), ...(whole ? ownWrappers(whole) : [])]) {
      if (n.getAttribute('aria-required') === 'true' || n.getAttribute('data-required') === 'true' || requiredClass(n)) return true;
      if ([...n.querySelectorAll('abbr[title*="equired" i], [class*="required" i], [class*="mandatory" i]')]
        .some((m) => visible(m) && (!m.contains(el) && requiredClass(m) && clean(m.textContent || '').length <= 12
          && !/optional/i.test(m.textContent || '')
          || m.matches('abbr[title*="equired" i]')))) return true;
      // (a star in an element of its own, whatever its class: "requiredStar", or none)
      if ([...n.querySelectorAll('span, sup, em, b, i, strong, abbr, div')]
        .some((m) => !m.contains(el) && !m.children.length && starMark(m) && ownStar(n, m, el, label))) return true;
    }
    // Taleo's questionnaire: "1. Are you over the age of 18? . Required" (Kforce's, live, Oct 2026)
    if (/[?.:]\s*\.?\s*required\s*$/i.test(label || '')) return true;
    // Oracle: a required row's label says so only by a class (its star is drawn by CSS)
    const row = el.closest('.input-row');
    if (row && row.querySelector('.input-row__label--required')) return true;
    const ff = el.closest('[data-automation-id^="formField"]');
    if (ff && ff.querySelector('abbr[title*="equired"], [class*="required" i]')) return true;
    // a file box the group around it says is required ("Your resume/CV is required - upload your document here":
    // EMD's, live run 19, Oct 11), when what it names is the box's own (not an attachments box beside it)
    if (el.type === 'file') {
      let up = el.parentElement;
      for (let i = 0; up && i < 4; i++, up = up.parentElement) {
        const said = (up.innerText || up.textContent || '').slice(0, 400);
        const m = said.match(/\b(resume|cv|cover letter|transcript)s?\b[^.!?\n]{0,40}\b(?:is|are) required\b/i);
        if (m) return new RegExp('\\b' + m[1] + '\\b', 'i').test(label || '') && !/optional/i.test(label || '');
      }
    }
    return false;
  };
  const optionLabel = (el) => {
    const l = labelEl(el);
    if (l && txt(l)) return txt(l);
    const named = clean(el.getAttribute('aria-label') || labelledBy(el));
    if (named) return named;
    // (a choice whose words are a label beside it that names nothing, Phenom's "<label>Yes</label><input type=radio
    // value=true>": the words, never the value "true")
    if (el.type === 'radio' || el.type === 'checkbox') {
      const beside = besideText(el, true);
      if (beside && beside.length <= 60) return beside;
    }
    return clean(el.value || txt(el));
  };
  // The words beside a check box with no label of its own: the text of its own wrapper, up to the
  // first one that holds another box (UKG Pro's Create Account consent, live, Oct 2026: "By checking
  // this box, I have read and agree to the Consent and Privacy Policy*" in a span after the box).
  const CHOICE = CONTROL + ', [role="checkbox"], [role="radio"], [role="switch"]';
  // a file list's boxes (Taleo's), and the file a row of one is for (its "Select the file: <name>" box's title)
  const FILE_BOX = /^(select the file:\s*\S.*|(this )?document is (a|the|your) (resume|cv))$/i;
  const fileOfRow = (row) => {
    for (const b of row.querySelectorAll('input[type="checkbox"]')) {
      const m = clean(b.title || '').match(/^select the file:\s*(.+)$/i);
      if (m) return m[1];
    }
    return '';
  };
  const besideText = (el, spaced = false) => {
    for (let n = el.parentElement, d = 0; n && n !== document.body && d < 3; n = n.parentElement, d++) {
      if ([...n.querySelectorAll(CHOICE)].some((x) => x !== el && !el.contains(x))) return '';
      const copy = n.cloneNode(true);
      copy.querySelectorAll('button, [role="button"], input, select, textarea, script, style').forEach((x) => x.remove());
      if (spaced) copy.querySelectorAll('*').forEach((x) => x.insertAdjacentText('afterend', ' '));  // (<span>Day</span><small>6am</small>)
      const t = clean(copy.textContent);
      if (t) return t.length < 300 ? t : t.slice(0, 297).replace(/\s+\S*$/, '') + '…';
    }
    return '';
  };
  // The repeated block a field sits in, e.g. "Work Experience 2" or "Education 1". Not the field's
  // own group: Workday's date is a group labelled by the date's label ("From"), inside the block,
  // and (live, Oct 2026) a fieldset whose legend is that label. Nor a group Workday names for the date's value
  // ("current value is MM/YYYY", around the date's parts: live, Dec 2026): the climb goes on to the block.
  const HEADING = ':scope > h2, :scope > h3, :scope > h4, :scope > h5, :scope > legend, :scope > [role="heading"], :scope > div:first-child > h3, :scope > div:first-child > h4';
  const bare = (t) => clean(t).replace(/[\s*:]+$/, '').toLowerCase();
  const BLOCK_NAME = /\b(?:work|experience|employment|education|school|licen[cs]e|certification|reference)/i;
  // A legend that is only its own container's id ("QUESTIONNAIRE-3-746" in #jsqData.QUESTIONNAIRE-3-746, "jsqData" in
  // #jsqData: Phenom's): no name of a section. By the id alone, never by the look of the words ("Reference-1",
  // "Education-2" and "workExperience" are blocks' names: the review of Dec 19)
  const idOnly = (node, t) => !!node.id && (node.id === t || node.id.endsWith('.' + t));
  // (and then only one numbered or written as code, that names no block and no other person: a form whose generator
  // puts a property's key where it has no title has "References" over #References, "emergencyContact" over
  // #jsqData.emergencyContact, and those are the sections their boxes are under: the second review of Dec 19)
  const machineName = (node, t) => idOnly(node, t) && (/\d/.test(t) || /^[a-z]+[A-Z][A-Za-z]*$/.test(t))
    && !BLOCK_NAME.test(t) && !/contact|emergency|refer|depend|benefici|guardian|spouse|parent|relative|family/i.test(t);
  const sectionOf = (el, own) => {
    let node = el.parentElement;
    for (let d = 0; node && d < 12; d++, node = node.parentElement) {
      const role = (node.getAttribute('role') || '').toLowerCase();
      const container = role === 'group' || role === 'region' || node.tagName === 'FIELDSET' || node.tagName === 'SECTION';
      let t = container ? labelledBy(node) : '';
      if (!t) {
        // the last heading before the field: "Work Experience 2" sits beside block 2, after block 1
        const hs = Array.from(node.querySelectorAll(HEADING)).filter((h) => h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING);
        t = hs.length ? txt(hs[hs.length - 1]) : '';
      }
      // (UKG Pro's blocks: a form region its aria-label numbers, "Work Experience 2", with no heading: Desert
      // Financial's, run 55. Only a block's name: never a whole application's "Step 2 of 3" or its requisition number)
      const region = role === 'form' ? clean(node.getAttribute('aria-label') || '') : '';
      if (!t && BLOCK_NAME.test(region) && /\b\d+\s*$/.test(region)) t = region;
      if (t && machineName(node, t)) t = '';
      if (!t || t.length > 80 || (own && bare(t) === bare(own)) || /^current value is/i.test(t)) continue;  // (the field's own group)
      if (container || /\b\d+\s*$/.test(t)) return t;
    }
    return '';
  };
  // The block Workday's ids name ("workExperience-16--location", data-fkit-id
  // "workExperience-16--startDate"): what ties a box to the block of its neighbours
  const BLOCK_ID = /^(.+?-\d+)--/;
  const blockId = (el) => {
    const own = BLOCK_ID.exec(el.id || '');
    if (own) return own[1];
    const kit = el.closest('[data-fkit-id]');
    const m = kit && BLOCK_ID.exec(kit.getAttribute('data-fkit-id') || '');
    return m ? m[1] : '';
  };
  // Files an upload box has already sent: Workday's box empties after each upload and lists the
  // file below it ("resume.pdf  Successfully Uploaded!"), and Eightfold's stays empty beside the
  // file's own buttons ("Replace", "Delete file resume.pdf", "Preview file: resume.pdf") under
  // "File upload completed successfully". So an empty box isn't one still to fill: its value is
  // the file's name, where the page gives it. Looks only in the box's own field: stops at the
  // first wrapper holding another form control, or another upload box, shown or not (Workday's
  // My Experience: the Cover Letter's box, emptied of a file kept from before, read the
  // Resume/CV list's file as its own, and the cover letter written for the job never went in).
  // A second file input within the box's own field (the wrapper around it and its own label), with
  // no label of its own or the same ones, and hidden or beside it in its own wrapper, is the same
  // upload's (a drop zone's hidden twin). A box's labels are all its aria-labelledby names:
  // "docs-legend rl" and "docs-legend cl" are a group's two boxes (its legend, then each one's own),
  // never one upload; and a shown box of its own row, unlabelled or named only by the section's
  // heading, is another upload (the review's third round: the Cover letter box read the resume's file).
  const FILE_BUTTON = /^(?:delete|remove|preview|download|view|open) file:?\s+(.+)$/i;
  const UPLOADED = /\bfile upload completed\b|\bupload(?:ed)? (?:completed? )?successfully\b|\bsuccessfully uploaded\b/i;
  const fileLabels = (el) => {
    const named = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
      .map((id) => document.getElementById(id)).filter(Boolean);
    if (named.length) return named;
    const label = (el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`) : null) || el.closest('label');
    return label ? [label] : [];
  };
  const sameUpload = (el, x) => {
    const mine = fileLabels(el);
    if (!mine.length) return false;
    const own = mine[mine.length - 1];  // (the field's own label: a group's legend comes first)
    let field = el.parentElement;
    while (field && !field.contains(own)) field = field.parentElement;
    const theirs = fileLabels(x);
    return !!field && field.contains(x)
      && (!theirs.length || theirs.length === mine.length && theirs.every((l, i) => l === mine[i]))
      && (x.getClientRects().length === 0 || x.parentElement === el.parentElement);
  };
  const uploadedNear = (el) => {
    // iCIMS keeps a file sent with its form in a hidden box named after its own ("<name>_FileName"), shown nowhere once
    // its page is back (Valley Health's, run 144: read as empty, the resume went up again, and the page with it)
    const kept = el.id && el.id.endsWith('_File') ? document.getElementById(el.id.slice(0, -'_File'.length) + '_FileName') : null;
    if (kept && kept.type === 'hidden' && clean(kept.value)) return clean(kept.value);
    for (let n = el.parentElement, d = 0; n && d < 6; n = n.parentElement, d++) {
      if (Array.from(n.querySelectorAll('input, select, textarea')).some((x) => x !== el && x.type !== 'hidden'
          && (x.type === 'file' ? !sameUpload(el, x) : x.getClientRects().length > 0))) break;
      const items = Array.from(n.querySelectorAll('[data-automation-id="file-upload-item-name"], '
        + '[data-automation-id*="fileName" i], [class*="file-name" i], [class*="filename" i]')).map(txt).filter(Boolean);
      const buttons = Array.from(n.querySelectorAll('button, [role="button"], a')).filter((b) => b.getClientRects().length > 0)
        .map((b) => clean(b.getAttribute('aria-label') || txt(b)));
      items.push(...buttons.map((t) => (FILE_BUTTON.exec(t) || [])[1]).filter(Boolean));
      if (items.length) return Array.from(new Set(items)).join(', ');
      if (buttons.some((t) => /^replace(?: file)?$/i.test(t)) || UPLOADED.test(txt(n))) return 'uploaded';
    }
    return '';
  };
  // Text a widget displays beside its input (react-select's chosen value). Only looks inside
  // the widget itself: stops at the first wrapper that holds other form controls.
  const shownNear = (el) => {
    for (let n = el.parentElement, d = 0; n && d < 3; n = n.parentElement, d++) {
      const others = Array.from(n.querySelectorAll('input, select, textarea, button')).filter((x) => x !== el && x.type !== 'hidden');
      if (others.length) break;
      const copy = n.cloneNode(true);
      copy.querySelectorAll('label, legend, input, [role="listbox"], [role="option"], [aria-live]').forEach((x) => x.remove());
      // (the box's required mark beside it is no choice: "*" or "(required)" in an element of its own, before or after
      // all else there; never one within words, "A*", nor a choice that says "Required")
      const walk = document.createTreeWalker(copy, NodeFilter.SHOW_TEXT), said = [];
      while (walk.nextNode()) if (walk.currentNode.data.trim()) said.push(walk.currentNode);
      const mark = (x) => !!x && x.parentNode !== copy && /^\s*(?:[*✱＊∗]+|\(required\))\s*$/i.test(x.parentNode.textContent);
      while (mark(said[0])) said.shift().data = '';
      while (mark(said[said.length - 1])) said.pop().data = '';
      const t = clean(copy.textContent);
      if (t && t.length < 120) return t;
    }
    return '';
  };
  // Choices shown as pills (Eightfold's location picker shows "Singapore" with a Remove
  // button beside a read-only input): look in the smallest wrapper that holds no other
  // input, leaving out any open menu.
  const pillsNear = (el) => {
    for (let n = el.parentElement, d = 0; n && d < 6; n = n.parentElement, d++) {
      if (Array.from(n.querySelectorAll('input, select, textarea')).some((x) => x !== el && x.type !== 'hidden')) break;
      const pills = Array.from(n.querySelectorAll('[data-automation-id="selectedItem"], [class*="selected" i] [class*="label" i], [class*="pill" i] [class*="label" i]'))
        .filter((p) => !p.closest('[role="listbox"], [role="option"]')).map(txt).filter(Boolean);
      if (pills.length) return Array.from(new Set(pills));
    }
    return [];
  };
  const tag = (el, id) => { el.setAttribute('data-ja-id', id); return id; };
  // A site that adds a block by copying one (jQuery's clone) copies our ids too: the copy
  // gets new ones, or filling block 2 would write into block 1.
  const assigned = new Map();
  const usedIds = new Set();
  const idOf = (el) => {
    if (assigned.has(el)) return assigned.get(el);
    let id = el.getAttribute('data-ja-id');
    // (only an id of our own shape is kept: one a page set itself, quotes and all, would steer the desk's selectors:
    // the review of Oct 15)
    if (!id || usedIds.has(id) || !/^[\w.:-]{1,80}$/.test(id)) id = tag(el, newId());
    usedIds.add(id);
    assigned.set(el, id);
    return id;
  };
  const gidOwners = new Map();
  const ownGid = (el, attr) => {
    let gid = el.getAttribute(attr);
    // (our own shape only, as idOf keeps: one a page set itself never becomes a selector, the review of 0.3.188)
    if (!gid || !/^[\w.:-]{1,80}$/.test(gid) || (gidOwners.has(gid) && gidOwners.get(gid) !== el)) {
      gid = newId();
      el.setAttribute(attr, gid);
    }
    gidOwners.set(gid, el);
    return gid;
  };

  // "search", "job-search", "jobSearchForm"; not "research" ("toyotaresearchinstitute")
  const isSearchName = (s) => !!s && (/(^|[^a-zA-Z])search/i.test(s) || /[a-z]Search/.test(s));
  const HONEYPOT = /for robots|robots only|if you('| a)?re (a )?human|not (be )?(filled|entered) by humans|honey ?pot|leave this field (blank|empty)/i;
  const fields = [];
  const fieldEls = new Map();  // each field's element (a group's first member), for the aside pass
  const blockIds = new Map();  // a field's blockId, where its box has one
  const passwordBoxes = [];
  const seen = new Set();
  const groups = new Map();
  // (and a jQuery UI selectmenu's button, a span standing in for its hidden select: BrassRing's security questions,
  // run 67, never read, so the desk could only leave them to the person)
  const sel = 'input, textarea, select, button[aria-haspopup="listbox"], [role="button"][aria-haspopup="listbox"], '
    + '[role="combobox"], [role="radio"], [role="checkbox"], [role="switch"], '
    + '.cx-select-pills-container button.cx-select-pill-section';  // (Oracle's pills: a choice each)
  /*PILL_ON*/
  for (const el of document.querySelectorAll(sel)) {
    if (seen.has(el)) continue;
    seen.add(el);
    const tagName = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (tagName === 'input' && ['hidden', 'submit', 'button', 'image', 'reset'].includes(type)) continue;
    // ARIA 1.1 combobox wrappers contain the real input; skip the wrapper.
    if (role === 'combobox' && tagName !== 'input' && el.querySelector('input')) continue;
    const pill = tagName === 'button' && !!el.closest('.cx-select-pills-container') && el.classList.contains('cx-select-pill-section');
    const isChoice = type === 'radio' || type === 'checkbox' || role === 'radio' || role === 'checkbox' || role === 'switch' || pill;
    const shown = visible(el) || (isChoice && visible(labelEl(el))) || type === 'file';
    if (!shown) continue;
    const hiddenBy = el.closest('[aria-hidden="true"]');
    if (hiddenBy && type !== 'file') {
      // What an open dialog hides behind it isn't the form, but Paycom's Quick Apply wraps
      // its own fields in aria-hidden inside its dialog: those are the form.
      const dialog = el.closest('[aria-modal="true"], [role="dialog"]');
      if (!dialog || !dialog.contains(hiddenBy)) continue;
    }

    if (isChoice) {
      const isRadio = type === 'radio' || role === 'radio';
      let container = el.closest('fieldset, [role="radiogroup"], [role="group"]');
      // (Oracle's pills with no radio role: several may be chosen, so a group to tick every one that applies; its
      // question is the list's aria-label, its choices that list's buttons)
      if (pill && !isRadio) container = el.closest('.cx-select-pills-container');
      if (!container && isRadio && !el.name) {
        // ARIA radios with no name and no group: one question's options share a wrapper (each three elements deep in
        // it on TEKsystems' own form, where every choice was read as a question of its own with no name, Dec 25 2026)
        for (let n = el.parentElement, d = 0; n && d < 5 && !container; n = n.parentElement, d++) {
          if (n.querySelectorAll('[role="radio"], input[type="radio"]').length > 1) container = n;
        }
      }
      // Unnamed boxes inside a container a <label for> points at (Phenom's questionnaire: a div with an id, its question
      // the label for that id, the boxes with no name, all under one fieldset): that container is the group, that label
      // its question; never the fieldset round every question
      if (!el.name && !pill) {
        for (let n = el.parentElement, d = 0; n && d < 6 && n !== document.body; n = n.parentElement, d++) {
          // (a group the page marks itself is that group, whatever labelled box is round it; and one box alone under
          // a label is that box, an agreement's tick among them, never a group of one)
          if (n.matches('fieldset, [role="radiogroup"], [role="group"]')) break;
          if (!n.id || !containerLabel(n)) continue;
          // (and never one that holds several questions' boxes, each lot in a wrapper of its own under it)
          const all = n.querySelectorAll('input[type="' + el.type + '"]').length;
          let apart = false;
          for (let m = el.parentElement; m && m !== n; m = m.parentElement) {
            const some = m.querySelectorAll('input[type="' + el.type + '"]').length;
            if (some > 1 && some < all) { apart = true; break; }
          }
          if (all > 1 && !apart) { container = n; byLabel.add(n); }
          break;
        }
      }
      // Same-named check boxes in different blocks are each block's own (Workday names every job's
      // "I currently work here" alike): one group per block, never one across them
      const block = !isRadio && el.name ? '@' + sectionOf(el, '') : '';
      // (a row's "I currently work here" is its own box, though every row names it alike and no block tells them apart:
      // Michaels' Phenom, live Dec 23)
      // (never one of a question's different choices, "Currently employed" beside "Unemployed": only where every box
      // sharing its name, or its group, says the same words)
      const tickedHere = PHENOM && !isRadio && /currently (?:work|employed)|\bi (?:still )?work here\b/i.test(optionLabel(el))
        && (el.name ? [...document.querySelectorAll('input[type="checkbox"][name="' + CSS.escape(el.name) + '"]')]
          : container ? [...container.querySelectorAll('input[type="checkbox"], [role="checkbox"]')] : [el])
          .every((p) => optionLabel(p) === optionLabel(el));
      const key = tickedHere ? 'c:e:' + idOf(el) : (isRadio ? 'r:' : 'c:') + (el.name ? 'n:' + el.name + block : container ? 'g:' + ownGid(container, 'data-ja-gid') : 'e:' + idOf(el));
      if (!groups.has(key)) groups.set(key, { isRadio, container, members: [] });
      groups.get(key).members.push(el);
      continue;
    }

    let kind = 'text';
    let options = null;
    let value = el.value;
    // a jQuery UI selectmenu's button ("<id>-button") and the hidden select it stands for: its choices and whether
    // it's required are the select's
    const twin = role === 'button' && el.id && el.id.endsWith('-button')
      ? document.getElementById(el.id.slice(0, -'-button'.length)) : null;
    const native = twin && twin.tagName === 'SELECT' ? twin : null;
    // (BrassRing's search box standing for a select of several choices: the question itself, not a site's search)
    const standIn = tagName === 'input' && role === 'combobox' && standsFor(el) && standsFor(el).multiple ? standsFor(el) : null;
    const cx = role === 'combobox' ? cxTicked(el) : null;  // (Oracle's multi-select: its pills)
    // (and no other element acting as a button: a site's own menus, a header's language picker, aren't its form)
    if (role === 'button' && !['button', 'input', 'select', 'textarea'].includes(tagName) && !native) continue;
    // (the select such a search box stands for is that box's question, never one of its own: BrassRing's hides it only
    // with its stylesheet, its style attribute garbled)
    if (tagName === 'select' && el.multiple && el.id
        && document.querySelector(`input[select="${CSS.escape(el.id)}"][role="combobox"]`)) continue;
    if (tagName === 'textarea') kind = 'textarea';
    else if (tagName === 'select') {
      kind = 'select';
      options = Array.from(el.options).map((o) => clean(o.text)).filter(Boolean);
      // (nor its own first choice that only asks for one, "Select your state" with a value of its own, or a greyed one
      // it opens on, "<option disabled selected>Gender</option>": nothing chosen, as for a jQuery UI menu's list)
      // (only a prompt: a first choice whose words start by asking, "Select Gender", "Select Your Highest Level of
      // Education", whatever its value; never an answer such as "Choose not to disclose" or "Select if you prefer not
      // to say": the review, round 2)
      const PROMPT = /^\s*(?:-+\s*)?(?:please )?(?:select|choose|pick)(?![\w-])/i;  // (never "Pick-up shifts")
      const ANSWERS = /\b(?:not|decline[sd]?|prefer|don'?t|do not|wish)\b/i;
      value = Array.from(el.selectedOptions).filter((o) => o.value !== '' && !o.disabled
        && !(o.index === 0 && PROMPT.test(o.text) && !ANSWERS.test(o.text)))
        .map((o) => clean(o.text)).join(', ');
    } else if (type === 'file') {
      kind = 'file';
      value = Array.from(el.files || []).map((f) => f.name).join(', ') || uploadedNear(el);
    }
    else if (type === 'password') { kind = 'password'; value = el.value ? '(set)' : ''; }
    else if (tagName === 'button' || native || (role === 'combobox' && tagName !== 'input')) {
      kind = 'listbox';
      value = txt(el);
      if (native) {
        options = Array.from(native.options).map((o) => clean(o.text)).filter(Boolean);
        // (its button shows the placeholder, "Select question", whatever its value: "", or "-1")
        const chosen = Array.from(native.selectedOptions).filter((o) => o.value !== '' && !o.disabled
          && !(o.index === 0 && /^\s*(?:-+\s*)?(?:select|choose|please select|pick)\b/i.test(o.text)));
        // (a multiselect's button reads "Choose..." whatever is ticked: what's ticked is its value, BrassRing's
        // "Please check each applicable box", run 87)
        if (native.multiple) value = multiTicked(el, native).join(', ');
        else if (!chosen.length) value = '';
      }
    }
    else if (role === 'combobox' || el.getAttribute('aria-autocomplete') === 'list'
             || el.getAttribute('data-uxi-widget-type') === 'selectinput') {  // Workday's search prompts (2026)
      kind = 'combobox';
      // its chosen items sit beside the input's own box, in the prompt's outer container
      const workday = el.closest('[data-automation-id="multiSelectContainer"]')
        || el.closest('[data-automation-id="multiselectInputContainer"]');
      const pills = cx ? cx : standIn ? searchTicked(el, standIn)
        : workday ? Array.from(workday.querySelectorAll('[data-automation-id="selectedItem"], [class*="selected" i] [class*="label" i]')).map(txt).filter(Boolean)
        : pillsNear(el);
      if (pills.length) value = pills.join(', ');
      else if (workday || standIn || cx) value = '';  // text left in its search box isn't a choice; nor is "0 items selected"
      else if (!el.value) value = shownNear(el);  // react-select shows the choice beside an empty input
      if (standIn) {  // (its choices, where the select holds them; BrassRing's lists them only once opened)
        const named = Array.from(standIn.options).filter((o) => o.value !== '').map((o) => clean(o.text)).filter(Boolean);
        if (named.length) options = named;
      }
    }
    // A site's own search box (header, nav, search form) is not part of the application.
    if (el.closest('[role="search"], header, nav') || (type === 'search' && !standIn)) continue;
    const form = el.closest('form');
    if (form && [form.getAttribute('action'), form.id, form.getAttribute('class')].some(isSearchName)) continue;
    let label = labelFor(el);
    // Upload widgets often label the input with its button ("Attach"); use the field's heading,
    // or for a hidden one the upload button right after it, which opens it and names what it takes
    // ("Upload Resume/CV": EMD's, Oct 2026)
    if (kind === 'file' && GENERIC_FILE.test(label) && el.getClientRects().length === 0) {
      const next = el.nextElementSibling;
      const t = next && next.matches('button, [role="button"]') ? txt(next) : '';
      if (t && t.length < 80 && /^(upload|attach|add|choose|select|browse)\b/i.test(t) && !GENERIC_FILE.test(t)) label = t;
    }
    if (kind === 'file' && GENERIC_FILE.test(label)) {
      for (let node = el.parentElement, d = 0; node && d < 5; node = node.parentElement, d++) {
        // the nearest heading *before* the input, so a big container doesn't hand back an earlier field's label
        const cands = Array.from(node.querySelectorAll('label, legend, [class*="label" i], h3, h4, [id$="-label"]'))
          .filter((c) => c.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)
          .map(txt).filter((t) => t && t.length < 80 && !GENERIC_FILE.test(t));
        if (cands.length) { label = cands[cands.length - 1]; break; }
      }
    }
    // Bot traps ("for robots only, do not enter if you're human") must never be filled.
    if (HONEYPOT.test(label) || HONEYPOT.test(el.name || '')) continue;
    const f = {
      id: idOf(el), kind, label, value: kind === 'password' ? value : clean(String(value || '')),
      required: isRequired(el, label) || [native, standIn].some((s) => !!s && (s.required
        || s.getAttribute('aria-required') === 'true' || s.getAttribute('ng-required') === 'true')),
    };
    // an account's security answer the desk put in for the person (browser.fill's `secret`): never read back. "(set)"
    // only for a real answer the desk saw go in; a list or menu still on its placeholder (whatever its value: "-1", or a
    // button's "Select question") has nothing; anything else in it, "(unconfirmed)"
    if (el.hasAttribute('data-ja-secret') && f.value) {
      const placeholder = /^\s*(?:-+\s*)?(?:select|choose|please select|pick)\b/i;
      const list = tagName === 'select' ? el : native;
      const unchosen = list
        ? !Array.from(list.selectedOptions).some((o) => o.value !== '' && !o.disabled
                                                      && !(o.index === 0 && placeholder.test(o.text)))
        : (kind === 'listbox' || kind === 'combobox') && placeholder.test(f.value);
      const kept = el.getAttribute('data-ja-secret-index');  // (the choice confirmed: another since is the person's)
      const moved = !!list && kept !== null && list.selectedIndex !== Number(kept);
      f.value = unchosen ? '' : el.getAttribute('data-ja-secret') === 'in' && !moved ? '(set)' : '(unconfirmed)';
    }
    if (tagName === 'input' && type && type !== 'text') f.input_type = type;
    // a box that takes a date: its own type, or a date picker's, by its hint or by the calendar it opens as a dialog
    // (Eightfold's "Preferred Start Date": a combobox hinted "Select date", issue #112, note 41); a hint that's a date's
    // form ("DD/MM/YYYY") as it is, for the order its parts go in
    const DATE_HINT = /^(?:(?:select|choose|pick|enter) (?:a )?date|[md]{1,2}([\/.\-])[md]{1,2}\1y{2,4}|y{4}([\/.\-])m{1,2}\2d{1,2})$/i;
    const dateHint = [el.getAttribute('placeholder'), el.getAttribute('aria-label')].map((h) => clean(h || ''))
      .find((h) => DATE_HINT.test(h));
    if (tagName === 'input' && (type === 'date' || dateHint
        || (el.getAttribute('aria-haspopup') === 'dialog' && /\bdate\b/i.test(label)))) {
      f.date = dateHint && !/date/i.test(dateHint) ? dateHint.toLowerCase() : true;
    }
    // a calendar's text box (react-datepicker's, Phenom's): a date in a form it doesn't take empties it as focus
    // leaves, so it's filled by the desk's date rules (browser_dates); never a time's box or a range's
    if (PHENOM && tagName === 'input' && type !== 'date' && !el.readOnly
        && el.closest('.react-datepicker__input-container, .react-datepicker-wrapper')
        && !/\btime\b/i.test(label.replace(/\b(full|part)[- ]?time\b/gi, ''))
        && !/^\d{1,2}:\d{2}| - /.test(el.value || '')) {
      f.date = f.date || true;
      f.calendar = true;
    }
    // a box the site marks as a phone's (iCIMS's "Number" beside its Phone Country Code: tel-national)
    const autocomplete = (el.getAttribute('autocomplete') || '').trim().toLowerCase().split(/\s+/).pop();
    if (tagName === 'input' && /^tel(-national|-local)?$/.test(autocomplete)) f.autocomplete = autocomplete;
    const section = sectionOf(el, label);
    if (section && section !== label) f.section = section;
    if (kind === 'text') {
      const dai = el.getAttribute('data-automation-id') || '';
      const al = clean(el.getAttribute('aria-label') || '');
      let sub = '';
      if (/month/i.test(dai)) sub = 'Month';
      else if (/year/i.test(dai)) sub = 'Year';
      else if (/day/i.test(dai) && /date/i.test(dai)) sub = 'Day';
      else if (al && al !== label && al.length < 40 && !label.includes(al)) sub = al;
      if (sub) f.sublabel = sub;
      if (role === 'spinbutton') f.role = 'spinbutton';
      // a text box that keeps only a number (UKG Pro's question box, autoNumeric's: run 147, anything else emptied)
      if (el.getAttribute('data-automation') === 'numeric-response'
          || /\bautoNumeric\s*:/.test(el.getAttribute('data-bind') || '')) f.numeric = true;
    }
    if (options) f.options = options;
    // a Workday search prompt: what it lists on opening is only its top level
    if (kind === 'combobox' && (el.getAttribute('data-uxi-widget-type') === 'selectinput'
        || el.closest('[data-automation-id="multiSelectContainer"], [data-automation-id="multiselectInputContainer"]'))) f.search = true;
    // Oracle's lookups (ZIP, City): what they list on opening is a default page ("00000, …"),
    // not the place searched for
    if (kind === 'combobox' && el.getAttribute('aria-haspopup') === 'grid') f.search = true;
    // SuccessFactors' paginated select: lists 100 entries at a time, the rest by search
    if (kind === 'combobox' && el.classList.contains('rcmpaginatedselectinput')) f.paged = true;
    if (el.multiple || (standIn && standIn.multiple) || (kind === 'combobox' && cx)) f.multiple = true;
    // a list whose first choice (or preset country) the desk judged the site's once: a pick of it since is the person's
    if ((kind === 'select' || kind === 'listbox' || kind === 'combobox') && el.hasAttribute('data-ja-default-judged')) f.judged = true;
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') f.disabled = true;
    if (el.readOnly) f.readonly = true;
    if (el.getAttribute('aria-invalid') === 'true') f.invalid = true;
    // a phone box of the international kind, by its own marks (phone widgets' wrappers, a "+1 ..." example in it)
    if (kind === 'text' && (/^\s*\+/.test(el.getAttribute('placeholder') || '') || el.closest('.iti, .intl-tel-input, .react-tel-input'))) f.intl = true;
    // the browser's own reading of a required box, read silently (its validity: never checkValidity() or
    // reportValidity(), which tell the page): still empty ("missing"), or holding what its own rules refuse, in a form
    // whose sending the browser checks ("bad": not one that turns the checks off, nor a box in no form)
    // (a choice the desk's press left selected and couldn't take out: not an answer, and the box is wrong)
    const wrong = el.getAttribute('data-ja-wrong');
    if (wrong && typeof f.value === 'string' && (f.value === wrong || f.value.split(', ').includes(wrong))) {
      f.value = '';
      f.invalid = true;
    } else if (wrong) el.removeAttribute('data-ja-wrong');  // (the box shows something else now: no mark)
    const validity = (native || standIn || el).validity;
    if (f.required && validity && !f.disabled && !f.readonly) {
      // (only where the value read here agrees: an upload widget empties its box once the file is sent, its name shown
      // beside it, and a search box's choice shows as a pill, the box itself empty: the review of the ready check)
      // ("bad" only for a box that isn't empty but holds what its rules refuse: an emptied upload box is neither)
      if (validity.valueMissing) { if (!f.value) f.missing = true; }
      else if (!validity.valid && el.form instanceof HTMLFormElement && !el.form.noValidate) f.bad = true;
    }
    // what the page says by a box it marks wrong, in the element the box names for it (the card's "The page it stopped
    // on": page_view)
    if (f.invalid || f.bad) {
      const names = (el.getAttribute('aria-errormessage') || el.getAttribute('aria-describedby') || '').split(/\s+/);
      const said = names.map((i) => i && document.getElementById(i)).filter((n) => n && visible(n)).map(txt)
        .filter((t) => t && t.length < 300).join(' ');
      if (said) f.site_says = said;
    }
    // a file box in a part of the page not drawn, one that holds its words too (a section folded shut or hidden, a step
    // not on show): not one the page asks for now. Not one an upload widget hides alone, beside its own button
    if (kind === 'file' && !visible(el)) {
      let hidden = null;
      for (let n = el.parentElement, d = 0; n && d < 6 && n !== document.body && !visible(n); n = n.parentElement, d++) {
        hidden = n;
      }
      if (hidden && clean(hidden.textContent || '')) f.unseen = true;
    }
    if (kind === 'file' && notTaken(el)) f.not_taken = notTaken(el);
    if (el.maxLength > 0 && el.maxLength < 100000) f.max_length = el.maxLength;
    // an identity number's box by its own name, whatever its label ("Number", name="ssn"): never shown (_kept_out)
    if (/(?:^|[^a-z])(?:ssn|itin|passport|social[^a-z]?sec)|taxid|tax[^a-z]id/i.test(`${el.name || ''} ${el.id || ''}`)) {
      f.id_number = true;
    }
    fields.push(f);
    fieldEls.set(f, el);
    const ofBlock = blockId(el);
    if (ofBlock) blockIds.set(f, ofBlock);
    if (kind === 'password') passwordBoxes.push(el);
  }

  // An upload that's only a button opening the site's own dialog, with no file box on the page ("Upload a Resume
  // Opens a dialog": the older SuccessFactors site's, APS's, the live check's plus probe Oct 11): read as the file
  // box it stands for, and filled through its dialog
  for (const b of document.querySelectorAll('[role="button"], button')) {
    if (b.getClientRects().length === 0 || b.disabled) continue;
    const said = clean([labelledBy(b), b.getAttribute('aria-label') || '', txt(b)].join(' '));
    const m = said.match(/\bupload (?:a |an |your )?(resume|cv|cover letter|transcript)\b/i);
    if (!m || !/\bopens? a (?:dialog|window)\b/i.test(said)) continue;
    const field = b.closest('.RCMFormField, [class*="attachmentField" i]') || b.parentElement;
    if (field && field.querySelector('input[type="file"]')) continue;  // (its own file box is read as itself)
    const lab = field && field.querySelector('label');
    const label = clean((lab ? (lab.textContent || '') : m[1]).replace(/^[\s*\u00a0]+/, '')) || m[1];
    if (fields.some((f) => f.kind === 'file' && f.label === label)) continue;
    // a file there already: its name shown in place of the upload's words, or the upload's tick
    const shown = field ? [...field.querySelectorAll('[id$="_attachDownloadLabelLink"], [class*="attachSuccess" i]')]
      .filter((x) => x.getClientRects().length > 0) : [];
    const link = field && field.querySelector('[id$="_attachDownloadLabelLink"]');
    const name = link && link.getClientRects().length > 0 && !/^upload\b/i.test(txt(link)) ? txt(link) : '';
    const f = { id: idOf(b), kind: 'file', label, value: name || (shown.length ? 'uploaded' : ''), opens_dialog: true,
                required: !!(lab && /\*/.test(lab.textContent || '')) || /\brequired\b/i.test(said) };
    const section = sectionOf(b, label);
    if (section && section !== label) f.section = section;
    fields.push(f);
    fieldEls.set(f, b);
  }

  // A resume asked by a heading, on a button that only offers to add one (Jobvite's "Add Resume*" and "Select", its
  // file boxes in a hidden menu labelled "File": Knight-Swift, live check of Dec 23, called ready with none): read as
  // the file box it stands for, required, and filled through the menu its own button opens. Only a heading that asks
  // for the document itself, never a question that mentions one ("May we share your resume?"), never a button already
  // read as a box nor a dropdown's. A site may keep its button after an upload, so the files named under the heading
  // are `listed`: which of them is this box's (never a line on how to name it, nor a file kept from an earlier visit)
  // is the browser's to say (browser_uploads: _file_in). `listed_beside`: the words on each one's own row, a site's
  // refusal of the file among them ("resume.pdf Upload failed", "resume.pdf (upload failed)"); `listed_marks`: what the
  // icons there are named; `listed_near`: the other words under the heading; `listed_words`: all of these, once
  // each.
  // `given`: a file was put in through this box since the page was loaded, by the desk or the person, whatever the page
  // says of it: the names listed there before (window.__jaFilesGiven: _mark_given), or null. A button offering
  // "another" one, with none named there, has its file already
  const RESUME_ASKED = /^(?:(?:add|attach|upload|select|choose)\s+)?(?:(?:a|an|your|my)\s+)?(?:resume|cv)(?:\s*(?:\/|or)\s*(?:resume|cv))?$/i;
  const FILE_NAMED = /^[^\n:]{0,150}[^\s.,(\/]\.(?:pdf|docx?|rtf|odt|pages|txt)(?:\s*\(([^)]*)\))?$/i;
  const SAYS_UPLOADED = /\s+(?:(?:was |is |successfully )*(?:uploaded|attached)(?: successfully)?)[.!]?$/i;
  // (the next part of the form: what it lists isn't this heading's)
  const NEXT_PART = 'h1, h2, h3, h4, h5, h6, legend, [role="heading"], input:not([type="hidden"]), select, textarea, [aria-haspopup]';
  const NONE_LISTED = {listed: [], listed_beside: [], listed_marks: [], listed_near: [], listed_words: []};
  const listedFiles = (heading, button) => {
    const files = [], words = [], marks = [];
    const menus = [];  // (a listed file's own "...", which ends nothing: the words after it are still its row's)
    const file = (name, at) => {
      files.push({name, at});
      const said = FILE_NAMED.exec(name)[1];  // ("resume.pdf (upload failed)")
      if (said) words.push({said, at});
    };
    const rowMenu = (n) => {
      if (!files.length || !n.matches('button, a, [role="button"]') || n.getAttribute('aria-haspopup') === 'listbox'
          || /^(?:select|add|attach|upload|choose|browse)\b/i.test(clean(n.getAttribute('aria-label') || txt(n)))) return false;
      let up = files[files.length - 1].at.parentElement;
      while (up && !up.contains(n)) up = up.parentElement;
      return !!up && !up.contains(heading) && !up.contains(button);
    };
    // (a site may keep its error there from the start, hidden or see-through)
    const inSight = (n) => n.getClientRects().length > 0
      && (!n.checkVisibility || n.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}));
    const iconSays = (n) => {
      const svg = n.tagName.toLowerCase() === 'svg';
      if (!svg && !n.matches('img, [role="img"]') && /\p{L}/u.test(n.textContent) || n.closest('button, a, [role="button"]')) return '';
      return clean(n.getAttribute('aria-label') || n.getAttribute('title') || n.getAttribute('alt')
                   || (svg && (n.querySelector('title') || {}).textContent) || '');
    };
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    walk.currentNode = heading;
    for (let n = walk.nextNode(); n; n = walk.nextNode()) {
      if (heading.contains(n)) continue;
      if (n.nodeType === Node.TEXT_NODE) {
        const whole = clean(n.textContent), said = whole.replace(SAYS_UPLOADED, '');  // ("resume.pdf uploaded")
        if (!whole || !inSight(n.parentElement)) continue;
        if (FILE_NAMED.test(said)) file(said, n);
        else if (!button.contains(n) && !menus.some((m) => m.contains(n))) words.push({said: whole, at: n});
        continue;
      }
      if (n.getClientRects().length === 0 || n === button) continue;  // (a see-through file box is another part's)
      if (n.matches(NEXT_PART)) {
        if (!n.matches('[aria-haspopup]') || !rowMenu(n)) break;
        menus.push(n);
        continue;
      }
      const icon = inSight(n) ? iconSays(n) : '';
      if (icon) marks.push({said: icon, at: n});
      const m = /^(?:delete|remove)(?: file)?:?\s+(.+)$/i.exec(n.getAttribute('aria-label') || '');
      if (m && FILE_NAMED.test(clean(m[1]))) file(clean(m[1]), n);
    }
    // (a file's row: the most that stands around its name without the heading, the button, another part or another file)
    for (const f of files) {
      f.row = f.at.parentElement;
      for (let up = f.row.parentElement; up && up !== document.body; up = up.parentElement) {
        if (up.contains(heading) || up.contains(button)
            || [...up.querySelectorAll(NEXT_PART)].some((n) => !menus.includes(n))
            || files.some((o) => o.name !== f.name && up.contains(o.at))) break;
        f.row = up;
      }
    }
    const said = (some) => some.map((w) => w.said.slice(0, 200));
    return {
      listed: files.map((f) => f.name),
      listed_beside: files.map((f) => said(words.filter((w) => f.row.contains(w.at)))),
      listed_marks: files.map((f) => said(marks.filter((w) => f.row.contains(w.at)))),
      listed_near: said(words.filter((w) => !files.some((f) => f.row.contains(w.at)))),
      listed_words: said(words),
    };
  };
  for (const b of document.querySelectorAll('[aria-haspopup][aria-labelledby]')) {
    if (b.getClientRects().length === 0 || b.disabled || !b.matches('button, [role="button"]')) continue;
    if (b.getAttribute('aria-haspopup') === 'listbox' || [...fieldEls.values()].includes(b)) continue;
    if (!/^(select|add|attach|upload|choose|browse)\b/i.test(txt(b))) continue;
    const said = labelledBy(b);
    if (!RESUME_ASKED.test(clean(said.replace(/[*✱＊∗]|\(required\)/gi, ' ')).replace(/\s*:$/, ''))) continue;
    if (b.getAttribute('aria-required') !== 'true' && !/[*✱＊∗]|\(required\)/i.test(said)) continue;
    if (fields.some((f) => f.kind === 'file' && f.label === said)) continue;
    const heading = byId((b.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)[0]);
    const there = heading ? listedFiles(heading, b) : NONE_LISTED;
    if (/\banother\b/i.test(txt(b)) && !there.listed.length) continue;
    const f = { id: idOf(b), kind: 'file', label: said, value: '', ...there,
                given: (window.__jaFilesGiven || {})[said] || null, opens_dialog: true, required: true };
    fields.push(f);
    fieldEls.set(f, b);
  }

  for (const g of groups.values()) {
    const first = g.members[0];
    const checkedOf = (m) => m.checked === true || m.getAttribute('aria-checked') === 'true' || pillOn(m);
    if (!g.isRadio && g.members.length === 1 && !g.members[0].classList.contains('cx-select-pill-section')) {
      let label = optionLabel(first);
      // "I have a preferred name" [x] Yes: the question is beside the box, not its label
      if (!label || /^(yes|no|y|true|i agree|agree|i accept|accept)$/i.test(label)) {
        let q = '';
        for (let n = first.parentElement, d = 0; n && d < 3 && !q; n = n.parentElement, d++) {
          q = labelledBy(n) || clean(n.getAttribute('aria-label') || '');
        }
        const legend = !q && first.closest('fieldset') && first.closest('fieldset').querySelector(':scope > legend');
        label = q || (legend && txt(legend)) || label;
      }
      // still nothing but the box's own value ("", or "on" for one with none): the words beside it
      if (/^(on|off|true|false|[01])?$/i.test(label)) label = besideText(first) || label;
      // nor beside it: a file list's box, by its title (Kforce's Taleo, the nightly of Oct 12: "Select the file:
      // resume.pdf" and "Document is a resume", one row a file), with its row's file and how many rows have that file.
      // Only those: another box's title ("I agree" beside a row's job alerts) isn't its question
      const titled = /^(on|off|true|false|[01])?$/i.test(label) && FILE_BOX.test(clean(first.title || ''))
        ? clean(first.title) : '';
      if (titled) label = titled;
      const single = { id: idOf(first), kind: 'checkbox', label, required: isRequired(first, label), value: checkedOf(first) };
      // (the box's own words where its label is another's, a fieldset's legend: where the box itself stands)
      const ownWords = first.labels && first.labels[0] ? txt(first.labels[0]) : '';
      if (ownWords && ownWords !== label) single.own = ownWords.slice(0, 200);
      // one the page marks wrong while it's unticked, as a group so marked (BrassRing's "Employment At Will", Edward
      // Jones' run 89: "Required" beside it, naming nothing)
      if (first.getAttribute('aria-invalid') === 'true' && !single.value) single.invalid = true;
      // (and the browser's own word that a required one is still unticked: its validity, read silently)
      if (single.required && first.validity && first.validity.valueMissing && !first.disabled) single.missing = true;
      const row = titled && first.closest('tr');
      if (row) {
        const table = row.closest('table') || row.parentElement;
        single.row_file = fileOfRow(row);
        single.same_file_rows = [...table.querySelectorAll('tr')].filter((r) => fileOfRow(r) === single.row_file).length;
      }
      const section = sectionOf(first);
      if (section && section !== label) single.section = section;
      fields.push(single);
      fieldEls.set(single, first);
      const ofBlock = blockId(first);
      if (ofBlock) blockIds.set(single, ofBlock);
      continue;
    }
    const gid = ownGid(first, 'data-ja-gid-member');
    const options = [];
    let value = g.isRadio ? '' : [];
    g.members.forEach((m, i) => {
      m.setAttribute('data-ja-id', gid + '.' + i);
      m.setAttribute('data-ja-gid-member', gid);
      const ol = optionLabel(m);
      options.push(ol);
      if (checkedOf(m)) { if (g.isRadio) value = ol; else value.push(ol); }
    });
    let label = groupQuestion(g.container, first);
    let whole = '';  // (a long one, cut as preceding() cuts it, and read whole for what the desk never agrees to)
    if (!label && (label = wordsBefore(g.members, options)).length >= 300) {
      whole = label;
      label = label.slice(0, 297).replace(/\s+\S*$/, '') + '\u2026';
    }
    const group = {
      id: gid, kind: g.isRadio ? 'radio_group' : 'checkbox_group', label, options, value,
      required: g.members.some((m) => isRequired(m, '')) || isRequired(g.container || first, label),
    };
    if (g.isRadio && !group.required && starAfterQuestion(g.container, first)) group.required = true;
    // a group the page marks wrong (Edwards Vacuum's Create Account, run 61: "This field is required" over its radios)
    // (while nothing's chosen, or the choice is the one marked: a mark the page left on one radio after another was
    // picked isn't about the group as it is now)
    const marked = g.members.filter((m) => m.getAttribute('aria-invalid') === 'true');
    if (marked.length && (!g.members.some(checkedOf) || marked.some(checkedOf))) group.invalid = true;
    // (a required group with nothing chosen, by the browser's own validity, read silently)
    if (group.required && !g.members.some(checkedOf) && g.members.some((m) => m.validity && m.validity.valueMissing
        && !m.disabled)) group.missing = true;
    const section = sectionOf(g.container || first);
    if (section && section !== label) group.section = section;
    // What the page says round a group found by its label alone: the words of the fieldset or group it stands in (its
    // legend, its name, the paragraph before its choices), which were the group's question before and are still read
    // for what the desk never agrees to (a waiver in a long legend over a bland "Please acknowledge": the second
    // review of Dec 19). Whole, never cut as a section's name is.
    if (g.container && byLabel.has(g.container)) {
      const outer = g.container.parentElement
        && g.container.parentElement.closest('fieldset, [role="radiogroup"], [role="group"]');
      const around = outer ? groupQuestion(outer, first) : '';
      if (around && around !== label && around !== section && !idOnly(outer, around)) group.around = around.slice(0, 2000);
    }
    if (whole) group.around = whole;
    fields.push(group);
    fieldEls.set(group, first);
  }
  // A box whose block wasn't found above takes the one its neighbours with the same block id are in
  const blockOf = new Map();
  for (const [f, b] of blockIds) if (f.section && !blockOf.has(b)) blockOf.set(b, f.section);
  for (const [f, b] of blockIds) {
    if (!f.section && blockOf.has(b) && blockOf.get(b) !== f.label) f.section = blockOf.get(b);
  }

  // The rows of a form that repeat for each job or school and carry no number of their own (Phenom's, live Dec 23): a row
  // is the smallest box holding one job title and one employer (or one school and its degree), grown while nothing else
  // is in it. Its boxes, dates among them, are that one row's (`row`), matched to the profile's entry by autofill.
  /*ROW_WORDS*/
  const rowSays = (f) => {
    // (under a line that only says what to put there: the heading before it)
    const over = rowNote(f.section) && Array.from(document.querySelectorAll('h1, h2, h3, h4, h5, h6, legend, [role="heading"]'))
      .filter((h) => visible(h) && !rowNote(clean(h.innerText)) && h.compareDocumentPosition(fieldEls.get(f)) & Node.DOCUMENT_POSITION_FOLLOWING).pop();
    const said = [camelSpaced(over ? clean(over.innerText) : f.section || '')];
    for (let n = fieldEls.get(f).parentElement; n && n !== document.body; n = n.parentElement) {
      if (n.tagName !== 'FIELDSET' && !/^(group|region)$/.test(n.getAttribute('role') || '')) continue;
      said.push(camelSpaced(n.id), clean(n.getAttribute('aria-label') || ''), labelledBy(n) || '');
    }
    return said.filter(Boolean).join(' / ');
  };
  const rowFields = PHENOM ? fields.filter((f) => fieldEls.get(f)) : [];
  const rowLabel = (f) => rowBare(f.label);
  const anchored = (re, kinds) => rowFields.filter((f) => kinds.includes(f.kind) && re.test(rowLabel(f))
    && !rowExcluded(rowSays(f)));
  const LISTS = ['combobox', 'listbox', 'select'];
  const rowTitles = anchored(ROW_TITLE, ['text']).concat(anchored({ test: ROW_LISTED_TITLE }, LISTS));
  const rowEmployers = anchored(ROW_EMPLOYER, ['text', ...LISTS]);
  const rowSchools = anchored(ROW_SCHOOL, ['text', 'combobox', 'listbox', 'select']);
  const anchors = [...rowTitles, ...rowEmployers, ...rowSchools];
  // what a row's boxes may be called (a question of the page's own, or a person's details, ends the row)
  const ROW_VOCAB = /title|position|role|company|employer|organi[sz]ation|supervisor|address|city|state|zip|postal|country|location|phone|contact|^from\b|^to\b|^start|^end|date|present|current|description|duties|responsibilit|salary|wage|\bpay\b|reason|school|university|college|institution|degree|major|minor|field of study|discipline|gpa|grade|result|graduat/i;
  // (and never when they can start, or what they want: a question about the person, not the row. A row's own end may be
  // to come: Michaels' "To(Actual or Expected)", "Expected Graduation Date")
  const HOPED = (l) => /\b(?:availab\w*|desired)\b/i.test(l)
    || /\bexpected\b/i.test(l) && !/^(?:to|until|end)\b|\b(?:graduat\w*|completion|end)\b/i.test(l);
  const vocab = (f) => { const l = rowLabel(f); return l.length <= 60 && ROW_VOCAB.test(l) && !HOPED(l) && (!l.endsWith('?') || /^may we contact/i.test(l)); };
  const A_SCHOOLS = /school|university|college|institution|degree|major|minor|field of study|discipline|gpa|grade|result|graduat|^(?:from|to|start|end)\b/i;
  // (what stands in a row beside those, too common a word to draw a box outside it in)
  const IN_ROW = /^(?:month|year|day)\b|^(?:employment type|type of employment|industry|business|(?:nature|type) of business|department|shift|hours)\b/i;
  const within = (n, list) => list.filter((f) => n.contains(fieldEls.get(f)));
  const headed = (n) => n.querySelectorAll('h1, h2, h3, h4, h5, h6, legend, [role="heading"]').length;
  // Is this box a row and not the whole form round one? Every box in it is a row's, it holds one heading at most, and
  // no box stands before that heading
  const oneRow = (n) => {
    const heads = n.querySelectorAll('h1, h2, h3, h4, h5, h6');
    return heads.length <= 1 && within(n, rowFields).every((f) => (vocab(f) || IN_ROW.test(rowLabel(f)))
      && !(heads[0] && fieldEls.get(f).compareDocumentPosition(heads[0]) & Node.DOCUMENT_POSITION_FOLLOWING));
  };
  // A row all the same, whatever else it asks and however many headings it has: one with a Delete of its own, or with
  // another beside it that asks the same. Never one with a way on in it or with the person's own details: the whole form
  const THEIRS = /^name$|\b(?:(?:first|last|middle|full|legal|preferred|sur|family|given) ?name|social security|gender|race|ethnic\w*|veteran|disabilit\w*|birth|sponsor\w*|authori[sz]ed|resume|hear about)\b/i;
  // (a name a job or a school had them under is that row's: "Last Name While Employed", "Full Name on Diploma")
  const NAMED_THERE = /\bname\b.*\b(?:while|diploma|degree|transcripts?|used|under)\b/i;
  // (what a row may ask, where another beside it asks the same: the whole form is there once)
  const EITHERS = (l) => HOPED(l) || /\be-?mail\b/i.test(l) || NAMED_THERE.test(l);
  const rowButtons = (n) => Array.from(n.querySelectorAll('button, [role="button"], input[type="submit"]'))
    .map((b) => (b.innerText || b.value || '').trim() || b.getAttribute('aria-label') || '');
  const asksOf = (n) => within(n, rowFields).map(rowLabel).sort().join('|');
  const ownRow = (n, all) => {
    const asks = within(n, rowFields).map(rowLabel).filter((l) => !/\b(?:supervisor|manager|employer|company)/i.test(l));
    return n.tagName !== 'FORM' && !n.querySelector('form') && !asks.some((l) => THEIRS.test(l) && !NAMED_THERE.test(l))
      && !rowButtons(n).some((t) => /\b(?:next|continue|submit|review|apply)\b/i.test(t))
      && (all.some((o) => o !== n && !o.contains(n) && !n.contains(o) && asksOf(o) === asksOf(n))
          || !asks.some(EITHERS) && rowButtons(n).some((t) => /^(?:delete|remove)\b(?!.*\b(?:files?|documents?|attachments?|resume|cv|letter|photo)\b)/i.test(t)));
  };
  // (the row itself, for its answers: a mark on the element that a copy of it, or a page drawn again, doesn't carry)
  const rowId = (n) => n.__jaRow || (n.__jaRow = 'r' + Math.random().toString(36).slice(2, 10) + (window.__jaRowCount = (window.__jaRowCount || 0) + 1));
  const rowsOf = (kind, starts, complete) => {
    if (!starts.length) return;
    const found = [], ids = new Map();
    // Of several schools, each that isn't told apart as a row: its boxes are asked as its own, never given the person's
    // main school, degree or dates
    const askTheRest = (rows) => {
      if (kind !== 'education' || starts.length < 2) return;
      const its = (f) => !f.other_row && !starts.includes(f) && A_SCHOOLS.test(rowLabel(f)) && !/\bhighest\b/i.test(rowLabel(f))
        && (vocab(f) || /\bgraduat/i.test(rowLabel(f)));
      const dated = (f) => /^(?:from|to|start|end)\b/i.test(rowLabel(f));
      // The boxes from a school on (or back) that may be its own, past a city or another such box: its dates to the first
      // the page asks for itself, its degree, major or GPA to the next school or heading of something else
      const beside = (a, way) => {
        const out = [], here = fieldEls.get(a);
        const between = (x, y) => !!(x.compareDocumentPosition(y) & Node.DOCUMENT_POSITION_FOLLOWING);
        let past = false;
        for (let k = rowFields.indexOf(a) + way; rowFields[k] && !starts.includes(rowFields[k]); k += way) {
          const f = rowFields[k], el = fieldEls.get(f);
          if (heads.some((h) => way > 0 ? between(here, h) && between(h, el) : between(el, h) && between(h, here))) break;
          if (its(f) && !(past && dated(f))) out.push(f);
          else if (!vocab(f) && !IN_ROW.test(rowLabel(f)) && !/\bgraduat/i.test(rowLabel(f))) past = true;
        }
        return out;
      };
      // (a heading over a part of a school, "Dates Attended", ends nothing, nor a question's own legend over its choices)
      const heads = [...document.querySelectorAll('h1, h2, h3, h4, h5, h6, legend, [role="heading"]')].filter((h) => visible(h)
        && !A_SCHOOLS.test(rowBare(txt(h))) && !/\b(?:education|dates?|attended)\b/i.test(txt(h)) && !(h.tagName === 'LEGEND'
          && !h.parentElement.querySelector('select, textarea, input:not([type="radio"]):not([type="checkbox"]):not([type="hidden"])')));
      const left = starts.filter((a) => !a.other_row && !rows.some((r) => r.contains(fieldEls.get(a))));
      // (a page may put each degree before its school: where one stands before the first and none after the last)
      const degrees = (fs) => fs.filter((f) => !dated(f));
      const first = left.length > 0 && degrees(beside(left[0], -1)).length > 0 && !degrees(beside(left[left.length - 1], 1)).length;
      const called = new Map();
      left.forEach((a) => {
        const n = least[starts.indexOf(a)] || fieldEls.get(a);
        const said = a.kind === 'text' && clean(a.value) ? clean(a.value).slice(0, 80) + ' (education)' : 'Education';
        called.set(said, (called.get(said) || 0) + 1);
        const row = { n: called.get(said), id: rowId(n), said };
        const own = [a, ...within(n, rowFields).filter(its), ...beside(a, 1).filter((f) => !first || dated(f)),
          ...(first || a === left[0] ? degrees(beside(a, -1)) : [])];
        own.forEach((f) => { f.other_row = row; });
      });
    };
    const least = starts.map((a) => {
      let n = fieldEls.get(a).parentElement;
      while (n && n !== document.body && !complete(n)) n = n.parentElement;
      return n && n !== document.body ? n : null;
    });
    // (a job only where the page says so: by the words over the row, its section's, or an Add that names them.
    // A row under words about references or relatives, or that asks who the person is, is theirs; any other is asked)
    const drawn = least.filter(Boolean);
    const KIND = /\b(?:work|employ\w*|experience|jobs?|careers?|positions? held)\b/i;
    const an_add = /^\W*add\b.*\b(?:experience|employment|job|position|employer)\b/i;
    const adds = rowButtons(document.body).some((t) => an_add.test(t));
    // (and so is one under a heading of people, or that asks a name beside an e-mail or a phone and no dates: a
    // supervisor's; the person's own name only where blocks alike each ask one, as the whole form asks it once)
    const asked = (n) => within(n, rowFields).map(rowLabel);
    const a_persons = (n) => {
      const asks = asked(n);
      if (!asks.some((l) => /^(?:e-?mail(?: address)?|(?:tele|mobile |cell )?phone(?: number)?)$/i.test(l))
          || asks.some((l) => /^(?:from|to|start|end)\b|\bdates?\b|\breason\b|\b(?:duties|responsibilit\w*|salary|wage|pay|month|year|current\w*|present)\b/i.test(l))) return false;
      return asks.some((l) => /^(?:(?:supervisor|manager|recommender|colleague|co-?worker|employee|person)(?:['\u2019]?s)?|their) (?:full |first |last )?name$/i.test(l))
        || asks.some((l) => /^(?:(?:full|first|last) )?name$/i.test(l)) && drawn.some((o) => o !== n && asksOf(o) === asksOf(n));
    };
    const theirs = (n) => within(n, rowFields).some((f) => ROW_A_PERSONS.test(rowLabel(f))) || rowOthers(n, drawn)
      || rowOver(n, drawn).some((t) => ROW_PEOPLE.test(rowBare(t))) || a_persons(n);
    // (School and Degree in one row say what it is, but under words about certificates: Greenhouse's has no heading; a Company and a Title may be anyone's)
    const named = (n) => {
      const over = [...rowOver(n, drawn), ...within(n, rowFields).slice(0, 1).map(rowSays)].map((t) => unbracketed(camelSpaced(t)));
      return kind === 'work' ? adds || over.some((t) => KIND.test(t)) : over.some(rowNames) || !over.some((t) => ADD_NOT.test(t));
    };
    // (what such a row is under, for its card: none of its boxes is the person's own either)
    const under = new Map();
    drawn.forEach((n) => {
      const others = theirs(n);
      if (!others && (named(n) || drawn.length < 2)) return;
      const over = rowOver(n, drawn);
      const said = over.find((t) => rowExcluded(camelSpaced(t)) || ROW_PEOPLE.test(rowBare(t))) || (others ? '' : over[0]) || '';
      under.set(said, (under.get(said) || 0) + 1);
      const row = { n: under.get(said), id: rowId(n), said: said.slice(0, 80) };
      for (const f of within(n, rowFields)) if (!f.section || others && !rowExcluded(f.section)) f.other_row = row;
    });
    for (let n of least) {
      const inner = n;
      if (!n || theirs(n) || !named(n) || !(oneRow(n) || ownRow(n, least.filter(Boolean)))
          || found.some((r) => r === n || r.contains(n) || n.contains(r))) continue;
      while (n.parentElement && n.parentElement !== document.body && within(n.parentElement, anchors).length
             === within(n, anchors).length && headed(n.parentElement) === headed(n)
             && within(n.parentElement, rowFields).every((f) => n.contains(fieldEls.get(f)) || vocab(f))) {
        n = n.parentElement;
      }
      found.push(n);
      ids.set(n, rowId(inner));
    }
    // one row alone is a row only where the page can add or remove them: a form that asks for a single job or school
    // (NEOGOV's step) is read as it always was
    const more = kind === 'work' ? /^\W*add\b.*\b(?:experience|employment|job|position|work|item|another)\b/i
      : /^\W*add\b.*\b(?:education|school|item|another)\b/i;
    // (never a file's: "Add another file" or an upload's "Remove" says nothing of rows)
    const says = (b) => {
      const said = [b.innerText || b.textContent || '', b.getAttribute('aria-label') || ''];
      return /\b(?:files?|documents?|attachments?|resume|cv|letter|photo)\b/i.test(said.join(' ')) ? [] : said;
    };
    const buttons = Array.from(document.querySelectorAll('button, [role="button"]'));
    if (found.length === 1 && !buttons.some((b) => says(b).some((t) => more.test(t.trim()))
        || (found[0].parentElement.contains(b) && says(b).some((t) => /^\s*(?:delete|remove)\b/i.test(t))))) return askTheRest([]);
    found.sort((a, b) => a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1);
    found.forEach((n, i) => {
      for (const f of within(n, rowFields)) f.row = { kind, n: i + 1, id: ids.get(n) };
    });
    askTheRest(found);
  };
  rowsOf('work', rowEmployers, (n) => within(n, rowTitles).length === 1 && within(n, rowEmployers).length === 1);
  rowsOf('education', rowSchools, (n) => within(n, rowSchools).length === 1
    && rowFields.some((f) => n.contains(fieldEls.get(f)) && /degree|major|field of study|graduat/i.test(rowLabel(f))));

  /*WHOSE*/
  const SUBMIT = /\bsubmit\b|send (my )?application|finish (my )?application|complete (my )?application/i;
  // browser.FINALISH_RE and final_text: a form's own "Apply for this job", "Apply Now ›" sends it
  const FINALISH = /^(apply( now| online)?( for (this|the) (job|position|role|opening))?|apply to (this |the )?(job|position|role|opening)|send( now| (my )?application)?|finish|complete( (my )?application)?|confirm( and send)?)$/i;
  const finalText = (t) => t.replace(/\s+(arrow_forward|arrow_right_alt|chevron_right|navigate_next|east)$/i, '').replace(/[\s\u203a\u00bb\u2192>!.]+$/, '').trim();
  const POSTING_PAGE = /career(?:_|%5f)ns=job(?:_|%5f)listing(?:&|#|$)/i;  // browser.POSTING_PAGE_RE
  // A box of the site's own beside the application with a Submit of its own: the footer's
  // job alerts or newsletter sign-up. Its Submit is never the application's.
  const SIDE_BOX = /job alerts?|alerts? by e-?mail|e-?mail alerts?|newsletter|\bsubscribe\b|talent (?:community|network|pool)|notify me|similar (?:jobs|openings|roles)|stay (?:connected|in touch)/i;
  /*SIGN_IN_FORM*/
  /*OPEN_DIALOGS*/
  const boxesIn = (form) => [...form.elements].filter((e) => /^(INPUT|SELECT|TEXTAREA)$/.test(e.tagName)
    && !/^(hidden|submit|button|image|reset)$/i.test(e.type || '') && e.getClientRects().length > 0);
  // a heading that says its form signs the person up ("Sign up for Job Alerts", "Get Job Alerts", "Newsletter")
  const SIGN_UP = /^(?:(?:sign ?up|subscribe|register) (?:for|to)|get|create|set up|receive)\b.{0,30}\b(?:job alerts?|e-?mail alerts?|newsletter)|^(?:job alerts?|newsletter)$/i;
  // A sign-up whose own words stand outside its form, its button too maybe (Phenom's postings, the nightly of Dec 23:
  // "Get notified for similar jobs" over an email box, its Submit in the box's form or beside it), or a box to send the
  // job to a friend ("Email this job to", Texas Roadhouse's): told by the nearest block round it that has a heading
  // before it. That heading, close above the block's first box, says it's one; the block is small (three boxes at most,
  // one of them typed in, no file) and has a button of its own, none of which goes on with an application; and it isn't
  // the page's own part, headed by the job (an h1). Each block's headings are read once: every box of a long form climbs
  // the same ones
  const NOTIFY = /^(?:(?:get|be|stay) (?:notified|alerted)|notify me|(?:e-?mail|send|alert) me)\b.{0,40}\b(?:jobs|openings|roles|positions|opportunities)\b|^(?:join|sign ?up)\b.{0,30}\btalent (?:community|network|pool)\b/i;
  const SHARE = /^(?:e-?mail|send|share|forward) (?:this|the) (?:job|posting|position|opening|role)\b|^(?:tell|e-?mail|refer|share (?:this )?with|send (?:this )?to) (?:a|your) friends?\b/i;
  const GOES_ON = /\bapplications?\b|\bapply|\bnext\b|\bcontinue\b|^(?:review|save|start|begin|proceed|back|previous)\b/i;  // (never an "Applicant Privacy Notice")
  const blockHeads = new Map();
  const headsIn = (n) => {
    if (!blockHeads.has(n)) {
      blockHeads.set(n, [...n.querySelectorAll('h1, h2, h3, h4, h5, h6, [role="heading"]')].filter((h) => visible(h)));
    }
    return blockHeads.get(n);
  };
  const before = (a, b) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
  const signUpBlock = (n) => {  // (read once a block)
    const heads = headsIn(n);
    if (heads.some((h) => h.tagName === 'H1')) return false;
    const all = [...n.querySelectorAll('input, select, textarea')].filter((e) => !/^(?:hidden|submit|button|image|reset)$/i.test(e.type || ''));
    const boxes = all.filter((e) => visible(e) && !e.closest('[aria-hidden="true"]'));
    if (!boxes.length || boxes.length > 3 || boxes.some((e) => /^(?:file|password)$/.test(e.type))
        || !boxes.some((e) => e.tagName === 'INPUT' && /^(?:text|email|search|tel)$/i.test(e.type))) return false;
    const head = heads.filter((h) => before(h, boxes[0])).pop();
    if (!head || /\bapplications?\b|\bapply/i.test(txt(head))
        || !(SIGN_UP.test(txt(head)) || NOTIFY.test(txt(head)) || SHARE.test(txt(head)))) return false;
    const gap = document.createRange();
    gap.setStartAfter(head);
    gap.setEndBefore(boxes[0]);
    if (clean(gap.toString()).length > 200) return false;
    const own = [...n.querySelectorAll('button, input[type="submit"], input[type="button"], input[type="image"], '
      + '[role="button"], a[href]')].filter((b) => visible(b));
    const words = (b) => [b.value, txt(b), b.getAttribute('aria-label'), b.getAttribute('alt')].map((w) => clean(w));
    // (something to press between the heading and the box: the heading is of that, a posting's share links, not the box's)
    if (own.some((b) => before(head, b) && before(b, boxes[0]) && words(b).some((w) => w && !/^(?:close|dismiss|cancel|x|×)\b/i.test(w)))) return false;
    return own.some((b) => b.tagName !== 'A') && !own.some((b) => words(b).some((w) => GOES_ON.test(w)));
  };
  const blockVerdicts = new Map();
  const sideBlock = (el) => {
    for (let n = el.parentElement, d = 0; n && n !== document.body && d < 12; n = n.parentElement, d++) {
      if (n.matches('main, article, header, nav, [role="main"]')) return false;
      if (!headsIn(n).some((h) => before(h, el))) continue;
      if (!blockVerdicts.has(n)) blockVerdicts.set(n, signUpBlock(n));
      return blockVerdicts.get(n);
    }
    return false;
  };
  const sideBox = (el) => {
    const boxes = formOf(el) ? boxesIn(formOf(el)) : null;
    // one or two boxes, one of them for typing (an email address), and words about alerts
    const small = boxes && boxes.length >= 1 && boxes.length <= 2
      && boxes.some((e) => e.tagName === 'INPUT' && /^(text|email|search|)$/i.test(e.getAttribute('type') || ''));
    if (small && SIDE_BOX.test(formOf(el).innerText || '')) return true;
    // a few boxes in a form that says, by its own heading or its kind, it's a sign-up for job alerts or a newsletter
    // (CommonSpirit's "Sign up for Job Alerts", Dignity Health, run 82: an email, a job category, a location, Remote
    // and Job Type, and a spam trap hidden from the eye). Its heading is the nearest one shown before the boxes shown,
    // in a form that isn't the page's frame (one around its header, main or h1), and none of its own buttons goes on
    // with an application ("Submit Application" under "Job Alerts and Communication Preferences": the review's)
    const form = formOf(el);
    if (form && !form.querySelector('header, main, nav, aside, h1, [role="main"], [role="banner"]')) {
      const shown = boxes.filter((e) => visible(e) && !e.closest('[aria-hidden="true"]'));
      const heads = shown.length ? [...form.querySelectorAll('h2, h3, h4, h5, [role="heading"]')].filter((h) => visible(h)
        && (h.compareDocumentPosition(shown[0]) & Node.DOCUMENT_POSITION_FOLLOWING)) : [];
      const head = heads[heads.length - 1];
      // (all its ways on, by their words, values and names: "Submit Application" with the value "Submit", Taleo's
      // input "Save and Continue", a link's Next; and a heading that names the sign-up, close above its boxes, not a
      // talent pool's evergreen posting or a banner far above: the second review's)
      const own = [...form.querySelectorAll('button, input[type="submit"], input[type="button"], input[type="image"], '
        + 'a[href], [role="button"], [role="link"]')]
        .map((b) => [b.value, txt(b), b.getAttribute('aria-label'), b.getAttribute('alt')].join(' '));
      let gap = '';
      if (head) {
        const r = document.createRange();
        r.setStartAfter(head);
        r.setEndBefore(shown[0]);
        gap = clean(r.toString());
      }
      if (shown.length && shown.length <= 6 && !own.some((t) => /applica|apply|next|continue|review|save/i.test(t))
          && (head && gap.length < 200 && SIGN_UP.test(txt(head))
              || /job[\s_-]?alert|newsletter/i.test(form.getAttribute('data-form-type') || ''))) return true;
    }
    const foot = el.closest('footer, [role="contentinfo"]');
    if (foot && !(boxes && boxes.length > 2) && SIDE_BOX.test(foot.innerText || '')) return true;
    return !(boxes && boxes.length > 3) && sideBlock(el);
  };
  const ACTION = /apply|next|continue|review|submit|save|add|upload|sign ?in|log ?in|create (an |your |a new )?account|sign ?up|register|start|back|previous|edit|done|ok\b|accept|agree|use my last|autofill|manually|verify|confirm|remove|delete|forgot|reset|don['\u2019]?t have an account/i;
  // Up to 60 of the page's buttons. A dropdown's entries are choices in a field, not
  // things to do on the page: Eightfold draws them as buttons, and an open list of
  // referral sources or countries used to fill all 60 places before "Submit
  // application", so it was never seen. Submit and next-step buttons always make it in.
  // A link on to the rest of an application ("Fill Out Application" on the thank-you page after Five Guys' Phenom
  // short form): a way in like a posting's Apply. A link alone, never a button, which may send what's filled in; and
  // "Complete Application" stays a send's words (SUBMIT)
  const FINISH_LINK = /^(fill (out|in)( the| your)? application|complete (your|the) application)$/i;
  const actions = [];
  const actionEls = new Map();  // each button's element, for the form pass
  const STEP = /^(next|continue|save and continue|review|submit)/i;
  const COOKIE_BOX = '[id*="cookie" i], [class*="cookie" i], [aria-label*="cookie" i], [id*="onetrust" i], '
    + '[class*="onetrust" i], [id*="cybot" i], [id*="gdpr" i], [id*="truste" i]';
  // a "consent" box only when it speaks of cookies: not an account's own consent step (Northrop's Eightfold
  // "consentContainer" and its "auth-v2-consent-submit-button", live, Oct 2026)
  const CONSENT_BOX = '[id*="consent" i], [class*="consent" i]';
  // or a banner known by its words alone (the review of Oct 15): a dialog, or a box fixed to the page, named nothing,
  // whose opening words speak of cookies ("We use cookies…", "Cookie Notice"), short, with no box to fill in: not a
  // sticky header with a cookie link, an app's fixed shell or a privacy notice that mentions cookies in passing (its
  // review)
  const spoken = (n) => {
    const t = (n.innerText || n.textContent || '').replace(/\s+/g, ' ').trim();
    return t.length < 800 && /cookie/i.test(t.slice(0, 40))
      && !n.querySelector('input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"]):not([type="button"]):not([type="submit"]), select, textarea');
  };
  const spokenBox = (n) => {
    for (; n && n !== document.body && n !== document.documentElement; n = n.parentElement) {
      const p = getComputedStyle(n).position;
      if ((p === 'fixed' || p === 'sticky' || n.matches('[role="dialog"], [role="alertdialog"], dialog[open]')) && spoken(n)) return n;
    }
    return null;
  };
  // Buttons drawn as web components (UKG's <ukg-button>, whose real button is in its shadow root) count too,
  // and links whose address is in data-href, followed by the site's script on a click (KPMG's Apply Now).
  const BUTTONS = 'button, [role="button"], input[type="submit"], input[type="button"], a[href], a[data-href], '
    + '[data-tag-name="button"], '
    + 'ukg-button, sl-button, mwc-button, ion-button, vaadin-button, fluent-button, md-filled-button, md-outlined-button, '
    + 'md-text-button, md-filled-tonal-button, md-elevated-button';
  for (const el of document.querySelectorAll(BUTTONS)) {
    if (el.getAttribute('aria-haspopup') === 'listbox' || !visible(el)) continue;
    // a Google map's own controls (Benchmark's posting, live, Oct 2026: drawn afresh all the while) are
    // never an application's buttons
    if (el.closest('.gm-style') && !el.closest('.gm-style-iw, .gm-style-iw-c')) continue;  // (not its info window's)
    const role = el.getAttribute('role');
    // Workday draws a form's own button hidden (aria-hidden) under a div of its own that takes the click
    // (data-automation-id="click_filter", role="button"), named for the button or not at all (KLA's Sign
    // In's is "Submit", live, Oct 2026). The cover reads as the button it covers, and the hidden button,
    // which does nothing when pressed, says it's covered.
    const under = role === 'button' && !txt(el) && el.nextElementSibling;
    const covers = under && under.matches('button[aria-hidden="true"]') && clean(txt(under)) ? under : null;
    const coverOf = el.getAttribute('aria-hidden') === 'true' && el.previousElementSibling;
    const covered = !!coverOf && coverOf.getAttribute('role') === 'button' && !txt(coverOf) && visible(coverOf);
    const t = covers ? clean(txt(covers)) : clean(txt(el) || el.value || el.getAttribute('aria-label') || '');
    // A menu's entries are mostly site navigation, left out, but an open menu of ways to
    // apply (Qorvo's "Apply now ▾": Apply Now, Start apply with LinkedIn) holds the way in.
    const inMenu = role === 'menuitem' || !!el.closest('[role="menu"]');
    const applyItem = inMenu && !el.closest('[role="menubar"]') && /\bapply\b/i.test(t);  // not the site's top bar
    if (role === 'option' || el.closest('[role="listbox"]') || (inMenu && !applyItem)) continue;
    // (a link to read a privacy statement or terms may say more: Amkor's SuccessFactors "Please read and accept
    // the data privacy statement to proceed.", nightly live check Oct 11)
    if (!t || t.length > 60 && !(t.length <= 120 && /^(please )?(read|view|open)\b.*\b(privacy|terms)\b/i.test(t))) continue;
    // (and a link to read the statement is one to press, whatever else it says: Edwards Vacuum's SAP screen set, run 57,
    // "Read and acknowledge the data privacy statement.", in the label of a box greyed out until it's read)
    const finishes = PHENOM && el.tagName === 'A' && /^https?:/i.test(el.href || '') && !(el.getAttribute('href') || '').startsWith('#')
      && FINISH_LINK.test(finalText(t));
    if (el.tagName === 'A' && !finishes && !ACTION.test(t)
        && !/^(please )?(read|view|open)\b.*\b(privacy|terms)\b/i.test(t)) continue;
    const full = covers ? t : t + ' ' + (el.getAttribute('aria-label') || '');
    const formSubmit = el.type === 'submit' && !!formOf(el);
    // SuccessFactors' older sites show a posting inside a form whose submit is "Apply": with
    // nothing in the form to fill, it opens the application and sends nothing
    const opensApplication = formSubmit && POSTING_PAGE.test(location.href) && /^apply( now)?$/i.test(t)
      && ![...formOf(el).elements].some((e) => /^(INPUT|SELECT|TEXTAREA)$/.test(e.tagName)
        && !/^(hidden|submit|button|image|reset)$/i.test(e.type || '') && e.getClientRects().length > 0);
    // A progress bar's own entry: the step the page is on (aria-current="step"), or an item, with no words but its
    // own, of the very list that step is marked in (Phenom's "My Information, Application questions, Review" tabs:
    // Dutch Bros, the live check of Dec 13, where the desk pressed the bar's "Review" for the step's own Next). It
    // names a step: it is never the way on from this one, nor a Submit (a last step named "Review & Submit" is on
    // show on every step). Not a step's own button drawn inside its item of such a list, nor one in a list the bar
    // only sits in (a page laid out as a list), nor a Next or Continue, which is no step's name (its review).
    const BAR = 'ul, ol, [role="tablist"], [role="list"]', BAR_ITEM = 'li, [role="tab"], [role="listitem"]';
    const barItem = el.closest(BAR_ITEM);
    const bar = barItem && barItem.parentElement && barItem.parentElement.closest(BAR);
    const stepTab = el.getAttribute('aria-current') === 'step'
      || (!!bar && txt(barItem) === txt(el)
          && !/^(save (and|&) continue|continue|next|next step|proceed|go to next step)\b/i.test(t)
          && [...bar.querySelectorAll('[aria-current="step"]')].some((cur) => {
            const item = cur.closest(BAR_ITEM);
            return !!item && !!item.parentElement && item.parentElement.closest(BAR) === bar;
          }));
    const sends = stepTab ? '' : phffSends(el);  // (Phenom's newer form: its last step's Continue)
    const isSubmit = !stepTab && (!!sends || SUBMIT.test(full) || (formSubmit && FINALISH.test(finalText(t)) && !opensApplication));
    if (actions.length >= 60 && !isSubmit && !formSubmit && !STEP.test(t)) continue;
    const a = { id: idOf(el), text: t };
    if (applyItem) a.menu = true;
    // (and where it goes: its address may name the job it's for, another than this one)
    if (finishes) { a.way_link = true; a.href = el.href; }
    // a link in the site's own header or navigation, and where it goes: the site's "Apply Now" there (Station
    // Casinos' Oracle, live run 144: a link to its list of jobs) isn't a posting's own way in. Not a header in the
    // page's main part or its article: a posting's own, with its title and its Apply (the review)
    if (el.tagName === 'A' && el.closest('header, nav, [role="banner"], [role="navigation"]')
        && !el.closest('main, article, [role="main"]')) {
      a.site_nav = true;
      if (/^https?:/i.test(el.href || '')) a.goes_to = el.href;
    }
    // a saved draft's "Continue Application" link: where it goes, which says whose application it is (issue #112, note 38)
    if (el.tagName === 'A' && el.href && /^\s*continue\b.*\bapplication\s*$/i.test(t)) a.href = el.href;
    // A cookie banner's own buttons (OneTrust's sits at the very end of a long page, past
    // the page text the desk reads)
    const consent = el.closest(CONSENT_BOX);
    const box = el.closest(COOKIE_BOX) || (consent && /cookie/i.test(consent.innerText || '') ? consent : null) || spokenBox(el);
    if (box && box !== document.body && box !== document.documentElement) a.cookie = true;
    if (formSubmit) a.form_submit = true;
    if (isSubmit) a.is_submit = true;
    if (sends) a.sends = sends;
    else if (PHENOM && el.matches(PHFF_NEXT)) a.step_follows = true;  // (its own form says another step does)
    if (stepTab) a.step_tab = true;
    if (covered) a.covered = true;
    // how many boxes the form around a plain button shows: a page's script can send a
    // name-and-email box from its "Apply" too
    const around = !formSubmit && (formOf(el) || el.closest('form'));
    if (around && boxesIn(around).length) a.form_fields = boxesIn(around).length;
    if (isSubmit && !sends && sideBox(el)) a.aside = true;
    // (a Submit in a dialog open over the page: that dialog's own, where the page has one outside it)
    if (isSubmit && el.closest('[role="dialog"], [role="alertdialog"], dialog[open], [aria-modal="true"]')) a.in_dialog = true;
    // A button after a password box: a sign-in form's own "Sign In", not the one in the
    // site's header (Workday's opens a sign-in pop-up, and sends nothing)
    if (passwordBoxes.some((p) => p.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)) a.after_password = true;
    if (a.after_password && signInForm(el)) a.sign_in_form = true;
    // A "Create Account" in a form with two password boxes is that form's own button, which
    // creates the account (Workday draws it as a div, not a form's submit): never the way to
    // the form. Boxes a pop-up hides count too.
    if (/account|sign ?up|register/i.test(t)) {
      for (let n = el.parentElement; n && n !== document.body; n = n.parentElement) {
        const boxes = n.querySelectorAll('input[type="password"]').length;
        if (boxes) { if (boxes >= 2) a.account_form = true; break; }
      }
    }
    // A link or plain button after the password boxes, in the very form that holds two of them,
    // whatever it reads: that form's own, which a script sends (ApplicantStack's "Submit", a link
    // whose script calls form.submit()). A form's submit button says so already (form_submit).
    const ownForm = !formSubmit && a.after_password && (formOf(el) || el.closest('form'));
    if (ownForm && ownForm.querySelectorAll('input[type="password"]').length >= 2) a.in_account_form = true;
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') a.disabled = true;
    // A bare accept's own titles, in bold above it in the few lines that hold it and in no heading element (Dutch Bros'
    // Phenom "Applicant Privacy Notice" over its "I ACCEPT", live Dec 14): each bold line's whole words (never a link's,
    // a button's or a label's), all of them, which the terms gate reads as the gate's headings (pipeline._gate_about),
    // and the words of the lines that hold them (`lead_words`), read for what's never agreed to
    if (/^(i )?(accept|agree)$/i.test(t)) {
      for (let n = el.parentElement, up = 0; n && n !== document.body && up < 4; n = n.parentElement, up++) {
        if (clean(txt(n)).length > 1500) break;
        const leads = [...n.querySelectorAll('strong, b')].filter((b) => {
          const line = b.closest('p, div, li');
          return line && n.contains(line) && !b.closest('a, button, label, [role="button"]') && visible(b)
            && clean(txt(line)) === clean(txt(b)) && clean(txt(b)).length < 100
            && (b.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING);
        }).map((b) => clean(txt(b)));
        if (leads.length) { a.lead = leads.join(' | '); a.lead_words = clean(txt(n)).slice(0, 1500); break; }
      }
    }
    // A block's own Delete ("Education 2"'s): which block it deletes
    // (and whether it names that block, "Delete Education 2", not a file's or a pill's inside it)
    if (/^(delete|remove)\b/i.test(t)) {
      const sec = sectionOf(el, '');
      if (sec) a.section = sec;
      const named = clean(el.getAttribute('aria-label') || el.getAttribute('title') || t).toLowerCase();
      if (sec && named.endsWith(sec.toLowerCase())) a.names_block = true;
      else if (el.getAttribute('aria-label') || el.getAttribute('title')) a.names_other = true;
    }
    // A link to something already on show on this page (Phoenix Children's "Apply!" to its form,
    // #apply) only scrolls there; one to something hidden may be what shows it
    const anchor = el.tagName === 'A' && /^#([A-Za-z][\w:-]*)$/.exec(el.getAttribute('href') || '');
    const target = anchor && document.getElementById(anchor[1]);
    if (target && target.getClientRects().length > 0) a.same_page = true;
    // (to a form, or a place in one: which, as `form` numbers them below. Never a form round the link too, ASP.NET's
    // round the whole page: a place in that says nothing of its boxes)
    const goal = a.same_page ? target.closest('form') : null;
    if (goal && !goal.contains(el)) a.to_form = [...document.querySelectorAll('form')].indexOf(goal);
    actions.push(a);
    actionEls.set(a, el);
  }
  // A box in such a sign-up (a talent community's email and consent beside a posting) isn't the
  // application's either: not one in a form whose own button goes on with an application
  // ("Enter your email to start your application ... job alerts" and Apply)
  // (a step's own words, as pipeline's _STEP has them too)
  const APPLYISH = /^(apply|next|continue|start|begin|review|save (?:and|&) continue|proceed|go to next step|let['\u2019]?s get started)/i;
  const formAside = new Map();
  for (const f of fields) {
    const el = fieldEls.get(f);
    if (!el) continue;
    const form = formOf(el) || null;
    if (form && !formAside.has(form)) {
      const own = [...form.querySelectorAll('button, input[type="submit"], [role="button"]')].map((b) => b.value || txt(b));
      formAside.set(form, !own.some((t) => APPLYISH.test(t.trim())) && sideBox(el));
    }
    if (form ? formAside.get(form) : sideBox(el)) f.aside = true;
  }
  // A chat's own input box (a hiring chatbot's, or a helper's in a corner): the desk never types into it, and it is
  // none of the application's boxes. Never a question about chats: its whole label is the box's name, with no ":" or
  // "?", and a required box is the application's
  const CHAT_BOX = /^\s*chat(?: ?bot)? (?:user )?(?:input|message)(?: (?:box|field|area))?(?: with send button)?\s*$/i;
  for (const f of fields) {
    if ((f.kind === 'text' || f.kind === 'textarea') && !f.required && CHAT_BOX.test(f.label || '')) f.aside = f.chat = true;
  }
  // Which <form> each box and button is in: its index among this document's forms, left out for one in none. What
  // ties an email box to its own form's button, never to another form's beside it in the same frame (a job alerts
  // sign-up above a password reset)
  const forms = [...document.querySelectorAll('form')];
  const formIndex = (el) => {
    const form = formOf(el) || el.closest('form');
    return form ? forms.indexOf(form) : -1;
  };
  for (const [items, els] of [[fields, fieldEls], [actions, actionEls]]) {
    for (const item of items) {
      const el = els.get(item);
      const at = el ? formIndex(el) : -1;
      if (at >= 0) item.form = at;
    }
  }

  const errors = [];
  // A message that says a box is wanted or wrong ("This field is required", "Please select an option", "2 issues"),
  // never a form's own note on what's required ("Fields marked * are required")
  const SAYS_WANTED = /\b(?:required|must (?:be|have|enter|select|provide|choose|contain|match)|missing|invalid|is not valid|can(?:no|')?t be (?:blank|empty|left blank)|please (?:enter|select|fill|choose|provide|complete|correct|answer|upload|attach)|errors? found|\d+ (?:errors?|issues?|problems?))\b/i;
  const A_NOTE = /\b(?:fields?|questions?|items?) (?:marked|with)\b|\b(?:indicat|denot)(?:es?|ed)\b/i;
  const RULES = /\bpasswords?\b|\bmust contain\b|\bcharacters?\b/i;  // (a password's rules, on show from the start)
  const wanted = [];
  // (Workday's own alert under a box, data-automation-id="inputAlert": Banner Health's text area, run 99, "Error: The field
  // … is required and must have a value." in no alert role or "error" class)
  // (and, where they say a box is wanted, a polite live region's words and a box's message drawn by an "invalid" class,
  // Bootstrap's invalid-feedback: the owner's note 50, Oct 20, a job called ready with the page's own "required" shown)
  for (const el of document.querySelectorAll('[role="alert"], [aria-live="assertive"], [data-automation-id="errorMessage"], [data-automation-id="inputAlert"], [class*="error" i]:not(input):not(select):not(textarea), '
      + '[aria-live="polite"], [class*="invalid" i]:not(input):not(select):not(textarea):not(button):not(td)')) {
    const OWN = '[role="alert"], [aria-live="assertive"], [data-automation-id="errorMessage"], [data-automation-id="inputAlert"], [class*="error" i]';
    // (one around a message read on its own, or around a box, is never read whole: its label would be said as an error;
    // nor one inside a message read whole, nor a password's rules shown before anything is typed. Kept apart, as
    // "wanted": only the desk's check of a page before it's called ready reads them, the rest reads errors as before)
    const own = el.matches(OWN);
    if (!own && (!SAYS_WANTED.test(txt(el)) || A_NOTE.test(txt(el)) || RULES.test(txt(el)) || el.querySelector(OWN)
                 || el.querySelector('input, select, textarea')
                 || (el.parentElement && el.parentElement.closest(OWN)))) continue;
    // without icon-font glyphs (Amkor's "\ue0b1 Invalid email address or password"; an alert
    // that's only an icon says nothing)
    // (never a button or a link marked aria-live, as BrassRing's "Let's get started" is: probe 81; nor a checkbox's or a
    // radio's own label, as Oracle's are, "Disabled Veteran": Mayo Clinic, run 158, unless its words say a box is wanted;
    // a message drawn as a text box's label still is, and one that marks itself as an error, jQuery Validate's
    // <label class="error" for=…>)
    const boxLabel = el.matches('label') && el.control && /^(?:checkbox|radio)$/i.test(el.control.type || '');
    if ((el.matches('button, a[href], [role="button"], [role="link"]') || boxLabel && !SAYS_WANTED.test(txt(el)))
        && !el.matches('[role="alert"], [data-automation-id="errorMessage"], [data-automation-id="inputAlert"], '
                       + '[class*="error" i]')) continue;
    const t = txt(el).replace(/[\uE000-\uF8FF]/g, '').trim();
    if (!/[\p{L}\p{N}]/u.test(t)) continue;
    const r = el.getBoundingClientRect();
    if (r.width <= 1 || r.height <= 1) continue;  // screen-reader announcements ("… page is loaded")
    // (nor a site's word that it's on its way, EY's "Please wait..." in an alert, run 147: busy, never an error)
    if (/\bpage is loaded\b|^loading\b|^(?:please wait|redirecting(?: you)?)\b[\s,.!]*(?:\.\.\.|…)?$/i.test(t)) continue;
    if (!own) {
      if (t && t.length < 300 && visible(el) && !wanted.includes(t) && wanted.length < 10) wanted.push(t);
      continue;
    }
    if (t && t.length < 300 && visible(el) && !errors.includes(t)) errors.push(t);
    if (errors.length >= 10) break;
  }
  // A box marked invalid says what's wrong in what its aria-describedby points at (Workday's field alert, Banner
  // Health's text area, run 99: the page's own record of the answer shown in it was empty, and its "Error - <the
  // question>" button in Errors Found was longer than a button's words here, so nothing named the box): read as
  // the page's error where its words say something's wrong, never a plain hint
  // (never a box outside the application, a footer's job-alerts email box marked invalid at load, say: the review)
  alerts: for (const box of document.querySelectorAll('[aria-invalid="true"][aria-describedby]')) {
    if (sideBox(box) || box.closest(COOKIE_BOX)) continue;
    for (const id of box.getAttribute('aria-describedby').split(/\s+/)) {
      const el = id && document.getElementById(id);
      if (!el || el.matches('input, select, textarea, button, a[href]')) continue;
      const t = txt(el).replace(/[\uE000-\uF8FF]/g, '').trim();
      // (a box's own alert quotes its whole question, Workday's over 200 characters: room for one, where a page-wide
      // alert gets 300; the readers shorten what they show)
      if (!t || t.length >= 1000 || !/\b(error|required|invalid|must|missing|blank|problem|fix)\b/i.test(t)) continue;
      const r = el.getBoundingClientRect();
      if (r.width <= 1 || r.height <= 1) continue;  // (a screen reader's alone, as above)
      if (errors.length >= 10) break alerts;
      if (visible(el) && !errors.includes(t)) errors.push(t);
    }
  }
  // A choice question the page marks with a message of its own: an error element in the same wrapper as the question
  // and no other (Phenom's `<div class="form-field"><label>..</label><fieldset type="radio-group">..</fieldset>
  // <span class="phw-error-color">Field is required</span></div>`, Dutch Bros' "Would you like to receive emails..."):
  // read as the box marked invalid, which the desk asks (a page's own error over several boxes is never one's)
  const OWN_ERROR = '[role="alert"], [aria-live="assertive"], [class*="error" i], [class*="invalid" i], [class*="danger" i]';
  const MARKER = /^[\s*(]*(?:\*\s*)?(?:required|mandatory)[\s*).:]*$/i;  // (a required mark, never an error message)
  const FIELD_BOX = 'input:not([type="hidden"]), select, textarea, [role="combobox"], [role="listbox"]';
  for (const [f, rep] of fieldEls) {
    if (f.invalid || !['radio_group', 'checkbox_group', 'checkbox'].includes(f.kind)) continue;
    // (only while nothing's chosen: an answered question with a "* Required" beside it is no error)
    if (Array.isArray(f.value) ? f.value.length : f.value) continue;
    const own = f.kind === 'checkbox' ? [rep] : [...document.querySelectorAll('[data-ja-gid-member="' + CSS.escape(f.id) + '"]')];
    const others = [...fieldEls].filter(([o]) => o !== f).map(([o]) => clean(o.label || '').toLowerCase()).filter((l) => l.length >= 4);
    let marked = false;
    for (let n = (f.kind === 'checkbox' ? rep : (rep.closest('fieldset, [role="radiogroup"], [role="group"]') || rep)).parentElement, d = 0;
         n && d < 3 && n !== document.body && !marked; n = n.parentElement, d++) {
      // (the wrapper of several boxes, or of any other control: a file input, a dropzone's, is another field's)
      if (n.tagName === 'FORM' || [...n.querySelectorAll(FIELD_BOX)].some((c) => !own.includes(c))) break;
      for (const el of n.querySelectorAll(OWN_ERROR)) {
        if (el.contains(rep) || rep.contains(el) || el.matches('input, select, textarea, button, a, label')) continue;
        if (el.querySelector('input, select, textarea, button')) continue;
        const t = txt(el).replace(/[\uE000-\uF8FF]/g, '').trim();
        if (!t || t.length >= 300 || MARKER.test(t) || !SAYS_WANTED.test(t) || A_NOTE.test(t) || !visible(el)) continue;
        if (others.some((l) => t.toLowerCase().includes(l))) continue;  // (it names another box)
        const r = el.getBoundingClientRect();
        if (r.width > 1 && r.height > 1) { marked = true; break; }
      }
    }
    if (marked) f.invalid = true;
  }
  // The page's own notices: its alerts, status and live regions, banners, messages and headings, never one inside a list of
  // postings (a "Similar jobs" card's "You have already applied" is that job's, not this one's: the review of note 49).
  // A card of its own, the page's main content in one (Bootstrap's), isn't a list: one beside others like it is
  const BOX = 'article, [class*="card" i], [class*="tile" i], [class*="result" i]';
  const listed = (el) => {
    if (el.closest('li, [role="listitem"]')) return true;
    for (let box = el.closest(BOX); box; box = box.parentElement && box.parentElement.closest(BOX)) {
      const up = box.parentElement;
      if (up && Array.from(up.children).some((o) => o !== box && o.tagName === box.tagName
                                                 && o.className === box.className)) return true;
    }
    return false;
  };
  // Nor one after a heading over other postings ("Similar jobs", "You may also like"), unless the page's own alert or
  // live region (a toast drawn at the page's end); and one in a card of its own goes with the jobs the card names (its
  // links and headings: `card_notices`, this job's only where they're its title: the review of fix-ready-check, 3)
  const HEAD = 'h1, h2, h3, h4, h5, h6, [role="heading"]';
  const SIMILAR = /\b(?:similar|recommended|related|suggested|you (?:may|might) also like|other (?:jobs|openings|positions|roles|opportunities)|more (?:jobs|openings|positions|roles|opportunities))\b/i;
  const heads = Array.from(document.querySelectorAll(HEAD));
  const afterSimilar = (el) => {
    let last = null;
    for (const h of heads) {
      if (h === el || h.contains(el) || !(h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)) break;
      last = h;
    }
    return !!last && SIMILAR.test(txt(last));
  };
  const notices = [];
  const cardNotices = [];
  for (const el of document.querySelectorAll('[role="alert"], [role="status"], [aria-live], [class*="alert" i], '
      + '[class*="banner" i], [class*="notice" i], [class*="message" i], [class*="toast" i], [class*="flash" i], '
      + 'h1, h2, h3, h4')) {
    if (listed(el)) continue;
    const t = txt(el);
    if (!t || t.length >= 300 || !visible(el)) continue;
    const live = el.closest('[role="alert"], [role="status"], [aria-live]');
    if (!live && afterSimilar(el)) continue;
    const box = el.closest(BOX);
    if (box && !live) {
      const names = Array.from(box.querySelectorAll('a[href], ' + HEAD))
        .filter((n) => n !== el && !n.contains(el) && !el.contains(n)).map(txt).filter((n) => n && n.length < 120);
      if (cardNotices.length < 10) cardNotices.push({ text: t, names });
      continue;
    }
    if (!notices.includes(t)) notices.push(t);
    if (notices.length >= 20) break;
  }
  const headings = [];
  for (const el of document.querySelectorAll('h1, h2, h3, [data-automation-id="progressBarActiveStep"], [role="heading"]')) {
    const t = txt(el);
    if (t && t.length < 120 && visible(el) && !headings.includes(t)) headings.push(t);
    if (headings.length >= 8) break;
  }
  // Dialogs open over the page, each with all its buttons (an Eightfold form has more than the 60
  // above before its notice's "I Agree")
  const dialogs = openDialogs().map((d) => ({
    heading: d.heading, text: d.text, ...(d.cookie ? { cookie: true } : {}),
    buttons: [...d.el.querySelectorAll(BUTTONS)].filter(visible).map((b) => {
      const t = clean(txt(b) || b.value || b.getAttribute('aria-label') || '');
      const off = b.disabled || b.getAttribute('aria-disabled') === 'true';
      return t && t.length <= 60 ? { id: idOf(b), text: t, ...(off ? { disabled: true } : {}) } : null;
    }).filter(Boolean),
  }));
  // A loading indicator on show: Workday's dots where a step's questions go while it loads them
  // ([data-automation-id="loading"], KLA's, live, Oct 2026), its dots for a file going up, Workday's
  // Canvas dots elsewhere, or a part of the page marked busy (aria-busy, a progress bar with no value,
  // which a step's "2 of 6" bar has)
  const LOADING = '[data-automation-id="loading"], [data-automation-id*="loadingSpinner" i], '
    + '[data-automation-id*="loading-dots" i], [data-automation-id*="loadingDots" i], [data-part="loading-animation-dot"], '
    + '[aria-busy="true"], [role="progressbar"]:not([aria-valuenow]), '
    // (and Cornerstone's loading overlay over the whole page, its spinner in a box and the page greyed, while a
    // requisition's Apply Now stays disabled and without its words: Linde's, the live check's run 105; the site
    // removes it once loaded)
    + '[data-tag="Loading_spinner_tag"], .p-loading[data-tag], '
    // (and Workday's whole step still loading: its grey bars where a step goes, Baker Tilly's Create Account/Sign In, run 62)
    + '[data-automation-id="applyFlowLoadingPage"]';
  // and Workday's placeholder for a section still loading: a hidden "Loading" beside its grey bars (Wells Fargo's and
  // Hitachi's My Information after the account's sign-in, run 57: its Address, Email and Phone never came)
  const bones = () => [...document.querySelectorAll('div, span')].some((el) => el.childElementCount === 0
    && /^loading(?:\.\.\.|\u2026)?$/i.test((el.textContent || '').trim()) && el.nextElementSibling
    && el.nextElementSibling.getAttribute('aria-hidden') === 'true' && visible(el.nextElementSibling));
  // and a site's own word that it's on its way somewhere, on show: "Please wait...", "Loading...", "Redirecting..."
  // (EY's posting while it sent the applicant on to SuccessFactors, run 147: the desk took it for a page going
  // nowhere). Only those words alone, with their dots, in a box drawn on the page; never a screen reader's alone
  const waiting = () => [...document.querySelectorAll('div, span, p, [role="alert"], [role="status"]')].some((el) => {
    if (el.childElementCount > 2) return false;  // (the words' own box, a spinner beside them at most: cheap first)
    const t = (el.textContent || '').trim();
    if (t.length > 60 || !/^(?:(?:please wait|loading|redirecting(?: you)?)[\s,.!]*)+(?:\.\.\.|…)$/i.test(t)) {
      return false;
    }
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1 && visible(el) && !faded(el);  // (faded: below, read once busy is)
  });
  // and Workday's step still drawing: under its progress bar, only its loading dots, boxes with no words, no names and
  // nothing to press (Grand Canyon University's Create Account/Sign In, run 69: no automation id on them)
  const drawing = () => {
    const flow = document.querySelector('[data-automation-id="applyFlowPage"]');
    let bar = flow && flow.querySelector('[data-automation-id="progressBar"]');
    while (bar && bar !== flow && !bar.nextElementSibling) bar = bar.parentElement;
    const body = bar && bar !== flow ? bar.nextElementSibling : null;
    return !!body && visible(body) && !(body.innerText || '').trim()
      && !body.querySelector('input, select, textarea, button, a, [role="button"], [role="link"], iframe, img')
      && [...body.querySelectorAll('div, span')].filter((el) => {  // (drawn: the dots themselves, not empty wrappers)
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && !el.childElementCount && visible(el);
      }).length >= 3;
  };
  // and Workday's application frame mounted with nothing in it yet: no words and nothing to press, nor Workday's own
  // loading dots (those are its loading page, said as such): empty (Grand Canyon University's right after the
  // account's sign-in, run 91: only the site's header and footer), or holding only empty boxes (Baker Tilly's after
  // Apply Manually, the live check's run 117)
  const unmounted = () => [...document.querySelectorAll('[data-mfe-id="applyFlow"]')]
    .some((m) => !(m.textContent || '').trim() && !m.querySelector(LOADING)
      && !m.querySelector('[data-ja-id], input, select, textarea, button, a, [role="button"], [role="link"], iframe, img'));
  const empty = unmounted();
  // (one drawn fully transparent, itself or a wrapper, is no sign of loading: a page kept "busy" by an invisible
  // progress bar waited for nothing, the review of Oct 15)
  const faded = (el) => {
    for (let n = el, d = 0; n && d < 6 && n !== document.body; n = n.parentElement, d++) {
      if (getComputedStyle(n).opacity === '0') return true;
    }
    return false;
  };
  const busy = [...document.querySelectorAll(LOADING)].some((el) => visible(el) && !faded(el)) || bones() || drawing()
    || empty || waiting();
  // A tick, or a group of ticks, named by the page and not by what it asks: a button's usual words, or Phenom's step heading ("You are applying for -" over Texas Roadhouse's privacy tick, "Apply
  // Now" over the Venetian's text messages). It's named by its own words, or by those just above it; the name it had is
  // kept as `heading`, which the desk's rules still read, so what is ticked, asked or left is as it was
  const nameKey = (t) => clean(t).replace(/^[\s*]+|[\s*:\-\u2013\u2014]+$/g, '').toLowerCase();
  const PAGE_NAMES = /^(you are applying for|apply now|apply online|apply for this job|apply|submit|next|continue)$/;
  const h1Names = new Set([...document.querySelectorAll('h1')].filter(visible).map((h) => nameKey(txt(h))));
  const OWN_SAYS_LITTLE = /^(yes|no|y|true|on|off|[01]|i agree|agree|i accept|accept)?$/;
  const wordsAboveTicks = (boxes) => {  // (the last words before them, after any other box: never another's)
    const before = [...document.querySelectorAll('input:not([type="hidden"]), select, textarea, [role="checkbox"]')]
      .filter((c) => !boxes.includes(c) && (c.compareDocumentPosition(boxes[0]) & Node.DOCUMENT_POSITION_FOLLOWING));
    const last = before[before.length - 1];
    const said = [...document.querySelectorAll('p, label, legend, [class*="description" i]')].filter((e) => visible(e)
      && !e.querySelector('input, select, textarea') && !boxes.some((b) => b.labels && [...b.labels].includes(e))
      && (e.compareDocumentPosition(boxes[0]) & Node.DOCUMENT_POSITION_FOLLOWING)
      && (!last || (last.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING))
      && txt(e).length > 15 && !PAGE_NAMES.test(nameKey(txt(e))) && !h1Names.has(nameKey(txt(e))));
    const words = said.length ? txt(said[said.length - 1]) : '';
    return words.length <= 300 ? words : '';  // (a long consent above isn't a name: the choices are)
  };
  // All the words over a group's ticks, from the box or heading before them (`above`): what a tick among them agrees to
  // may stand there, whatever the group is called
  // (read once for the page: each group of a long form would look at every box of it again)
  let overTicks = null, lastOver = 0;
  const seenShown = new Map();
  const showsOnce = (el) => { if (!seenShown.has(el)) seenShown.set(el, visible(el)); return seenShown.get(el); };
  const allAboveTicks = (boxes) => {
    overTicks = overTicks || [...document.querySelectorAll('input:not([type="hidden"]), select, textarea, [role="checkbox"], '
      + '[role="radio"], [role="combobox"], [role="listbox"], button[aria-haspopup="listbox"], h1, h2, h3, h4, h5, h6, [role="heading"]')]
      .filter((e) => showsOnce(e) || [...(e.labels || [])].some(showsOnce));
    const precedes = (e) => !!(e.compareDocumentPosition(boxes[0]) & Node.DOCUMENT_POSITION_FOLLOWING);
    if (lastOver && !precedes(overTicks[lastOver - 1])) lastOver = 0;  // (groups come in the page's order, mostly)
    while (lastOver < overTicks.length && (boxes.includes(overTicks[lastOver]) || precedes(overTicks[lastOver]))) lastOver++;
    let at = lastOver - 1;
    while (at >= 0 && boxes.includes(overTicks[at])) at--;
    const over = at < 0 ? null : overTicks[at];
    if (over && over.contains(boxes[0])) return '';
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    if (over) walk.currentNode = over;
    const own = new Set(boxes.flatMap((b) => [...(b.labels || [])]));
    const said = [];
    for (let t = walk.nextNode(); t && precedes(t); t = walk.nextNode()) {
      if (!t.textContent.trim() || over && over.contains(t) || !showsOnce(t.parentElement)
          || t.parentElement.closest('button, script, style') || [...own].some((l) => l.contains(t))) continue;
      said.push(t.textContent);
    }
    return clean(said.join(' ')).slice(-4000);
  };
  const unnamedTicks = new Map();
  for (const f of fields) {
    if (f.kind !== 'checkbox' && f.kind !== 'checkbox_group') continue;
    const key = nameKey(f.label);
    const first = fieldEls.get(f);
    const boxes = !first ? [] : f.kind === 'checkbox' ? [first]
      : [...document.querySelectorAll('[data-ja-gid-member="' + f.id + '"]')];
    const above = boxes.length && (f.kind === 'checkbox_group' || PHENOM && PAGE_NAMES.test(key)) ? allAboveTicks(boxes) : '';
    if (above && above !== clean(f.label)) f.above = above;
    // (never by the page's h1, nor by the words of a button of the page's: they may be the question itself, "Which shifts
    // can you work?", or "Disability" on the button that folds it open)
    if (!PHENOM || !boxes.length || !PAGE_NAMES.test(key)) continue;
    let name = '', by = 'own';
    if (boxes.length === 1) name = optionLabel(boxes[0]) || besideText(boxes[0]);
    if (OWN_SAYS_LITTLE.test(nameKey(name))) {
      const over = wordsAboveTicks(boxes);
      by = over ? 'above' : boxes.length > 1 ? 'choices' : by;
      name = over || (boxes.length > 1 ? (f.options || []).filter(Boolean).join(' / ') : name);
    }
    name = clean(name);
    if (!name || nameKey(name) === key) continue;
    if (by === 'choices') {  // (what it asks isn't known: two such on a page are two questions)
      const nth = (unnamedTicks.get(name) || 0) + 1;
      unnamedTicks.set(name, nth);
      if (nth > 1) name += ' (' + nth + ')';
    }
    f.named_by = by;
    if (above) f.above = above;
    f.heading = f.label;
    f.label = name.length <= 300 ? name : name.slice(0, 297).replace(/\s+\S*$/, '') + '\u2026';
  }
  if (PHENOM) for (const f of fields) f.phenom = true;
  // and a window over the page that says nothing but that the site is loading (ApplicantStack's "Loading, please wait"
  // while it reads a resume, SCREEN's, live), which may write over boxes behind it. Never a dialog with anything to
  // press or fill in it, or one that says anything else
  const LOADING_SAID = /^(?:(?:loading|please wait|uploading|processing|parsing|reading|saving|submitting)(?: (?:your|the) (?:resume|cv|file|application))?[\s,.!\u2026-]*)+$/i;
  // (on the screen, and modal or over the middle of the page or of the form, as openDialogs looks: never a chat's
  // corner or one off the screen)
  const covers = (el) => {
    const r = el.getBoundingClientRect();
    const own = document.elementFromPoint((Math.max(r.left, 0) + Math.min(r.right, innerWidth)) / 2,
      (Math.max(r.top, 0) + Math.min(r.bottom, innerHeight)) / 2);
    if (!own || !el.contains(own)) return false;
    let modal = el.getAttribute('aria-modal') === 'true';
    try { modal = modal || el.matches(':modal'); } catch (e) { /* a browser without :modal */ }
    if (modal) return true;
    const middles = [[innerWidth / 2, innerHeight / 2]];
    const form = document.querySelector('form');
    if (form) {
      const r = form.getBoundingClientRect();
      middles.push([(Math.max(r.left, 0) + Math.min(r.right, innerWidth)) / 2,
        (Math.max(r.top, 0) + Math.min(r.bottom, innerHeight)) / 2]);
    }
    return middles.some(([x, y]) => { const hit = document.elementFromPoint(x, y); return !!hit && el.contains(hit); });
  };
  const loadingWindow = [...document.querySelectorAll('[role="dialog"], [aria-modal="true"], dialog[open], .modal')]
    .some((el) => visible(el) && !faded(el) && LOADING_SAID.test((el.innerText || '').replace(/\s+/g, ' ').trim())
      && ![...el.querySelectorAll('button, a[href], [role="button"], input:not([type="hidden"]), select, textarea')]
        .some((c) => c.getClientRects().length > 0) && covers(el));
  // and a loading layer over the page or the form, on any site (a Phenom step's dark layer and spinner, which says
  // nothing to assistive technology): a spinner, or a box around one, drawn over the middle, with nothing in it to
  // press or fill and no words but that it's loading. A spinner beside the form, or in a button, is none
  const SPINNING = LOADING + ', [role="progressbar"]:not([aria-valuenow]), [class*="spinner" i], [class*="loader" i], '
    + '[class*="loading" i]';
  // (a layer lies over a box or a button of the form: a box of the page marked busy that stands in its own place,
  // under nothing, is none)
  const liesOver = (n) => {
    const r = n.getBoundingClientRect();
    return [...document.querySelectorAll('input:not([type="hidden"]), select, textarea, button, [role="button"]')]
      .some((c) => {
        if (n.contains(c) || !visible(c)) return false;
        const b = c.getBoundingClientRect();
        return b.width > 0 && b.height > 0 && b.left < r.right && b.right > r.left && b.top < r.bottom
          && b.bottom > r.top;
      });
  };
  const layer = (el) => {
    for (let n = el, d = 0; n && d < 5 && n !== document.body && n !== document.documentElement; n = n.parentElement, d++) {
      if ([...n.querySelectorAll('input:not([type="hidden"]), select, textarea, button, a[href]')]
        .some((c) => c.getClientRects().length > 0 && visible(c))) return false;
      const words = (n.innerText || '').replace(/\s+/g, ' ').trim();
      if (words && !LOADING_SAID.test(words)) return false;
      const drawn = ['fixed', 'absolute'].includes(getComputedStyle(n).position);
      if (drawn && visible(n) && !faded(n) && covers(n) && liesOver(n)) return true;
    }
    return false;
  };
  const veiled = [...document.querySelectorAll(SPINNING)].some((el) => visible(el) && !faded(el) && layer(el));
  /*TWINS*/
  return { fields, actions, errors, ...(PHENOM ? { phenom: true } : {}), ...(wanted.length ? { wanted } : {}), ...(notices.length ? { notices } : {}),
           ...(cardNotices.length ? { card_notices: cardNotices } : {}),
           headings, dialogs, ...(busy || veiled ? { busy: true } : {}),
           ...(veiled ? { veiled: true } : {}),
           ...(loadingWindow ? { loading_window: true } : {}),
           ...(empty ? { empty_frame: true } : {}), step: stepOf() };
}
""".replace("/*ROWDEL*/", ROWDEL_JS).replace("/*TWINS*/", TWINS_JS).replace("/*SIGN_IN_FORM*/", SIGN_IN_FORM_JS).replace(
    "/*OPEN_DIALOGS*/", OPEN_DIALOGS_JS).replace("/*PILL_ON*/", PILL_ON_JS).replace("/*PHENOM*/", PHENOM_JS + NOT_TAKEN_JS).replace(
    "/*PHFF*/", PHFF_JS).replace("/*ROW_WORDS*/", ROW_WORDS_JS).replace("/*WHOSE*/", WHOSE_JS).replace(
    "/*STEP*/", STEP_JS)

# Is a dialog open over the page that the box with this id isn't in (OPEN_DIALOGS_JS)? Its heading
# (or "a dialog"), else null. Nothing is filled behind one. A cookie banner has its own rule.
NOTICE_OVER_JS = r"""
(id) => {
  /*OPEN_DIALOGS*/
  const el = document.querySelector(`[data-ja-id="${CSS.escape(id)}"], [data-ja-gid-member="${CSS.escape(id)}"]`);
  const over = openDialogs().find((d) => !d.cookie && !(el && d.el.contains(el)));
  return over ? (over.heading || 'a dialog') : null;
}
""".replace("/*OPEN_DIALOGS*/", OPEN_DIALOGS_JS)

# Fallback for custom-styled radios/checkboxes whose input is display:none.
CLICK_CHOICE_JS = r"""
(el) => {
  /*PILL_ON*/
  const l = (el.labels && el.labels[0]) || el.closest('label');
  (l || el).click();
  return el.checked === true || el.getAttribute('aria-checked') === 'true' || pillOn(el);
}
""".replace("/*PILL_ON*/", PILL_ON_JS)

# A check box drawn by the site: the real input is visually hidden (no size, clear, or clipped) and a square beside its
# words in the same label is what the person sees and presses, which turns the page's own model over (Hilton's Oracle
# legal-disclaimer: Knockout's `click: toggleAccepted`); a press on the hidden input or on the label's words reaches
# the input alone, and the page puts it back when it draws again. Gives that square (no words of its own, nothing
# pressable, roughly square, drawn, not inside the words) or null
# (any plain check box, or none or several to choose from).
MARK_SQUARE_JS = r"""
(el) => {
  if (el.tagName !== 'INPUT' || el.type !== 'checkbox') return null;
  const r = el.getBoundingClientRect();
  const cs = getComputedStyle(el);
  const hidden = r.width < 3 || r.height < 3 || parseFloat(cs.opacity) === 0 || cs.visibility === 'hidden'
    || cs.clipPath !== 'none' || /rect\(\s*0(px)?[ ,]+0(px)?[ ,]+0(px)?[ ,]+0(px)?\s*\)/.test(cs.clip || '');
  if (!hidden) return null;
  const label = (el.labels && el.labels[0]) || el.closest('label');
  if (!label) return null;
  const named = /(?:^|[\s_-])(?:check|checkbox|checkmark|tick)(?:[\s_-]|$|__)|__(?:button|box|square|mark)\b/i;
  // anything else the person could press, or a control of its own: never the square
  const OTHER = 'a, button, input, select, textarea, [role="button"], [role="link"], [aria-haspopup], [tabindex]';
  let squares = [...label.querySelectorAll('*')].filter((n) => {
    if (n === el || n.contains(el) || n.querySelector(OTHER)) return false;
    // (within the label alone: Oracle's whole page sits in a <main tabindex="-1">, the second review of Dec 16)
    for (let up = n; up && up !== label; up = up.parentElement) if (up.matches(OTHER)) return false;
    if ((n.textContent || '').trim()) return false;
    // (a wordless icon that says what it is for, or presses something of its own, is a tooltip's: never the square)
    if (!named.test((n.getAttribute('class') || '') + ' ' + (n.id || ''))
        && (n.hasAttribute('onclick') || n.getAttribute('title') || n.getAttribute('aria-label'))) return false;
    // (nor a mark inside the words: the required star sits in the span that holds the text itself)
    for (let up = n.parentElement; up && up !== label; up = up.parentElement) {
      if ([...up.childNodes].some((c) => c.nodeType === Node.TEXT_NODE && c.textContent.trim())) return false;
    }
    const b = n.getBoundingClientRect();
    if (b.width < 12 || b.height < 12 || b.width > 40 || b.height > 40 || Math.abs(b.width - b.height) > 4) return false;
    const st = getComputedStyle(n);
    return st.visibility !== 'hidden' && st.display !== 'none' && parseFloat(st.opacity) !== 0;
  });
  if (squares.length > 1) squares = squares.filter((n) => named.test((n.getAttribute('class') || '') + ' ' + (n.id || '')));
  return squares.length === 1 ? squares[0] : null;
}
"""

# Whether a check box, radio or Oracle pill is on now (the browser's read-back after it presses one)
CHOICE_ON_JS = r"""
(el) => {
  /*PILL_ON*/
  return el.checked === true || el.getAttribute('aria-checked') === 'true' || pillOn(el);
}
""".replace("/*PILL_ON*/", PILL_ON_JS)

VISIBLE_TEXT_JS = r"""
() => (document.body ? document.body.innerText : '').replace(/[ \t]+/g, ' ').replace(/\n{3,}/g, '\n\n').trim()
"""

# Every word the page shows, for a look that mustn't miss any (Browser.all_words): the drawn words, those of open shadow
# roots (innerText leaves them out), and what a box that can't be typed in says (a site's terms in a read-only box)
# What of a page's header or foot may be left out of a consent's reading: Workday's marked header and foot (`parts`; the
# others are SITE_WORDS_JS's), the job's title heading, and the words of each link and button, whole
WORKDAY_PARTS_JS = r"""
() => {
  const said = (sel) => [...document.querySelectorAll(sel)]
    .map((el) => (el.innerText || '').replace(/[ \t]+/g, ' ').replace(/\n{3,}/g, '\n\n').trim()).filter(Boolean);
  return { parts: said('[data-automation-id=header], [data-automation-id=footerContainer]'),
    title: said('[data-automation-id=jobTitleHeading]'), links: said('a, button, [role=link], [role=button]') };
}
"""
# What a box's form, and the page near the box, hold beside their words: null where the box's label holds a link, or
# there's a link or a closed fold but the page's known ones; else what's said in names, tooltips, pictures' words and
# read-only boxes, and what isn't drawn in the form (a hover tip's words)
NEAR_BOX_JS = r"""
(box) => {
  const drawn = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const links = 'a, area, [role=link]';
  if ([...(box.labels || [])].some((l) => l.querySelector(links))) return null;
  const aside = 'header, nav, footer, [role=contentinfo], [role=navigation], [data-automation-id=header], ' +
    '[data-automation-id=footerContainer]';
  const form = box.closest('form');
  let near = box;
  while (near.parentElement && near !== document.body && (near.parentElement.innerText || '').length <= 1500)
    near = near.parentElement;
  const all = new Set([near, form].filter(Boolean).flatMap((root) => [root, ...root.querySelectorAll('*')]));
  const known = /^\W*(?:(?:already have an account\W*)?sign in|forgot(?: your)? password|back to job posting|skip to main content)\W*$/i;
  const said = [];
  for (const el of all) {
    const shut = el.matches('[aria-expanded=false], details:not([open])');
    if (!drawn(el) || !(form && form.contains(el)) && el.closest(aside)) continue;
    const names = [el.getAttribute('aria-label'), el.getAttribute('title'), el.getAttribute('alt')];
    if (el.readOnly && typeof el.value === 'string') names.push(el.value);
    if (shut || el.matches(links)) {
      const all_of = [...names, el.innerText, ...[...el.querySelectorAll('[alt], [title], [aria-label]')]
        .flatMap((c) => [c.getAttribute('aria-label'), c.getAttribute('title'), c.getAttribute('alt')])]
        .map((s) => (s || '').trim()).filter(Boolean);
      if (!all_of.length || !all_of.every((s) => known.test(s))) return null;
    }
    said.push(...names.filter((s) => s && s.trim()));
  }
  const unseen = [];
  const texts = document.createTreeWalker(form || near, NodeFilter.SHOW_TEXT);
  while (texts.nextNode()) {
    const el = texts.currentNode.parentElement;
    if (el && !el.closest('script, style, noscript, template') && !drawn(el)) unseen.push(texts.currentNode.data);
  }
  return { said, unseen: unseen.join(' ').replace(/\s+/g, ' ').trim() };
}
"""
ALL_WORDS_JS = r"""
(apart) => {
  // `apart`: only the words that aren't the page's own text, so that what's drawn elsewhere can be told apart (true), or
  // all of a frame's ("frame")
  const parts = apart === true || !document.body ? [] : [document.body.innerText];
  const drawn = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const roots = [document];
  while (roots.length) {
    const root = roots.pop();
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) {
        roots.push(el.shadowRoot);
        for (const c of el.shadowRoot.children) if (!/^(style|script|slot)$/i.test(c.tagName) && drawn(c)) parts.push(c.innerText || '');
      }
      if ((el.tagName === 'TEXTAREA' || el.tagName === 'INPUT' && el.type === 'text') && (el.readOnly || el.disabled)
          && el.value.length >= 40 && drawn(el)) parts.push(el.value);
    }
  }
  return parts.join('\n').replace(/[ \t]+/g, ' ').replace(/\n{3,}/g, '\n\n').trim();
}
"""

# The lines of a page to type or draw in that the form reader gives no box for: editable text, a pad to draw on, and the
# boxes of a web component. Each by what names it (its label, else the words just before it): a
# signature among them is one the desk can't fill, nor tell filled (review_check.unfilled_signature)
UNREAD_LINES_JS = r"""
() => {
  const drawn = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const words = (el) => (el ? el.innerText || el.textContent || '' : '').replace(/\s+/g, ' ').trim();
  const BOX = 'input:not([type="hidden"]), select, textarea, canvas, [contenteditable=""], [contenteditable="true"], '
    + '[role="textbox"]';
  const out = [], roots = [document];
  while (roots.length) {
    const root = roots.pop(), inner = root !== document;
    for (const el of root.querySelectorAll('*')) if (el.shadowRoot) roots.push(el.shadowRoot);
    for (const el of root.querySelectorAll(BOX)) {
      if (el.hasAttribute('data-ja-id') || !drawn(el) || el.parentElement && el.parentElement.closest(BOX)) continue;
      const box = el.matches('input, select, textarea');
      if (box && !inner || /^(?:checkbox|radio|button|submit|reset|image|file|password)$/.test(el.type || '')) continue;
      const by = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
        .map((i) => words(root.getElementById(i))).join(' ').trim();
      let label = words(el.labels && el.labels[0]) || by || el.getAttribute('aria-label') || '';
      for (let n = el, d = 0; !label && n && n !== document.body && d < 4; n = n.parentElement, d++) {
        let prev = n.previousSibling;
        while (prev && (prev.nodeType === 8 || !(prev.textContent || '').trim() && !(prev.matches && prev.matches(BOX)))) prev = prev.previousSibling;
        if (!prev) continue;
        if (prev.nodeType === 1 && (prev.matches(BOX) || prev.querySelector(BOX))) break;
        label = words(prev);
        if (label.length > 80) label = '';
        break;
      }
      out.push(label || el.getAttribute('placeholder') || el.getAttribute('title') || el.id || '');
    }
  }
  return out.map((l) => l.trim()).filter(Boolean).slice(0, 40);
}
"""

# The words of a page's own foot and menus (a site's terms of use, a link to its arbitration agreement), which are no
# part of what its form says: each such part's, but for one in the form or a dialog, or that holds a button or a box. One
# that is a foot by its class alone counts only below the page's last box and button: a "card-footer" is any part's
# How many words a page's header, menus and footer hold, each counted once (pipeline._names_it_alone)
BANNER_WORDS_JS = r"""
() => {
  const all = 'header, nav, footer, [role=banner], [role=navigation], [role=contentinfo]';
  return [...document.querySelectorAll(all)].filter((el) => !el.parentElement.closest(all))
    .reduce((sum, el) => sum + (el.innerText || '').split(/\s+/).filter(Boolean).length, 0);
}
"""

SITE_WORDS_JS = r"""
() => {
  const drawn = (el) => el.getClientRects().length > 0;
  const last = [...document.querySelectorAll('button, input:not([type=hidden]), select, textarea, [role=button]')].filter(drawn).pop();
  return [...document.querySelectorAll('footer, nav, [role=contentinfo], [role=navigation], [id*=footer i], [class*=footer i]')]
  .filter((el) => drawn(el) && !el.querySelector('button, input, select, textarea, [role=button]')
    && !el.closest('form, dialog, [role=dialog], [aria-modal=true]')
    && (el.matches('nav, [role=navigation]') || !el.closest('main, [role=main]'))
    && (el.closest('footer, nav, [role=contentinfo], [role=navigation]') || !last
      || last.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING))
  .map((el) => (el.innerText || '').replace(/[ \t]+/g, ' ').replace(/\n{3,}/g, '\n\n').trim()).filter(Boolean);
}
"""

class Unopened(str):
    """The words of a window of the page that hasn't been opened (UNOPENED_TERMS_JS)."""


# The words out of sight of a page: of each section folded shut, and of each window not opened yet that a link beside a
# box to tick opens: what the box's terms say, on no page
# the person has seen (Oracle's "I agree with the terms and conditions": Station Casinos' hold a release)
UNOPENED_TERMS_JS = r"""
() => {
  const parts = [];
  const drawn = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const unseen = (el) => {  // the words of what isn't drawn (innerText has none), a line to a block
    const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let said = '', was = null;
    while (walk.nextNode()) {
      const at = walk.currentNode.parentElement;
      if (/^(style|script|summary|button)$/i.test(at.tagName)) continue;
      const block = at.closest('p, li, div, h1, h2, h3, h4, h5, h6, td, section, details');
      said += (block === was ? '' : '\n') + walk.currentNode.data.replace(/\s+/g, ' ');
      was = block;
    }
    return said;
  };
  const windows = 'dialog, [role=dialog], [role=alertdialog], .modal, [aria-modal=true]';
  // (never one inside another that isn't drawn either: that one's words hold it)
  const shut = [...document.querySelectorAll(windows)].filter((d) => {
    const over = d.parentElement?.closest(windows);
    return !drawn(d) && !(over && !drawn(over));
  });
  const plain = (s) => String(s || '').toLowerCase().replace(/&/g, ' and ').replace(/[^a-z0-9]+/g, ' ').trim();
  const text = (id) => document.getElementById(id)?.textContent;
  const names = new Map(shut.map((d) => [d, [d, ...d.querySelectorAll(windows)].flatMap((w) => [w.getAttribute('aria-label'),
    text((w.getAttribute('aria-labelledby') || '').split(/\s+/)[0]), w.querySelector('h1, h2, h3, h4, .modal-title')?.textContent]).map(plain).filter((n) => n.length > 4)]));
  const ticks = 'input[type=checkbox], input[type=radio], [role=checkbox], [role=radio]';
  const links = new Set(), seen = new Set(), pressed = 'a, button, [role=button], [role=link]';
  const take = (el) => { for (const a of el.querySelectorAll(pressed)) if (drawn(a)) links.add(a); };
  for (const t of document.querySelectorAll(ticks)) {  // the links in a box's label, or near it, whatever stands between
    for (const l of t.labels || []) take(l);
    for (let near = t.closest('label') || t; near && !seen.has(near); near = near.parentElement) {
      seen.add(near);
      if ((near.innerText || '').length > 1500) break;
      take(near);
    }
  }
  const opened = new Set();
  for (const a of links) {
    const said = plain(a.textContent);
    for (const at of [a.getAttribute('href'), a.getAttribute('aria-controls'), a.dataset.target, a.dataset.bsTarget]) {
      const id = String(at || '').replace(/^[^#]*#/, ''), el = id && document.getElementById(id);
      if (el && !drawn(el)) opened.add(shut.find((d) => d.contains(el)) || el);
    }
    if (said.length > 4) for (const d of shut) if (names.get(d).some((n) => n.includes(said) || said.includes(n))) opened.add(d);
  }
  for (const d of opened) parts.push(unseen(d));
  const folded = [];
  for (const roots = [document]; roots.length;) {  // (a web component's too)
    const root = roots.pop();
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) roots.push(el.shadowRoot);
      if (el.tagName === 'DETAILS' && !el.open && drawn(el)) folded.push(unseen(el));
    }
  }
  const tidy = (p) => p.replace(/[ \t]+/g, ' ').replace(/\n\s*\n/g, '\n').trim();
  return {opened: parts.map(tidy), folded: folded.map(tidy)};
}
"""
# For "agree to these same terms next time" (agreements.py): what a box's agreement is, and whether it can all be read.
# Offered in two shapes only: the box's label (or the one link or button in it or right beside it) opens one window or
# fold on this page; or the label is the whole agreement and names no document or place. `label`, the label's words
# (alt text among them, no character taken out); `windows`, the words of that window's terms as the card shows them;
# `html`, the element that holds those terms, whole; `links`, every a[href] in it as the browser gives it; `missing`,
# true where it is neither shape or a part of it can't be read; `part`, true where the label names a document its
# link and window don't (allowed only for terms on the read list, whose sums hold every word of the label). What stands
# outside the terms' element may have a tooltip of 12 words at most, and small pictures
BOX_TERMS_JS = r"""
(el) => {
  const windows = 'dialog, [role=dialog], [role=alertdialog], .modal, [aria-modal=true]';
  const plain = (s) => String(s || '').toLowerCase().replace(/&/g, ' and ').replace(/[^a-z0-9]+/g, ' ').trim();
  const DOC = /terms|condition|polic|notice|agreement|arbitrat|release|waiver|consent|privacy|disclosure|statement|handbook|\brules\b|code of/ig;
  const PLACE = /\b(above|below|foregoing|preceding|following|attached|enclosed|herein|hereunder|this (page|site|website))\b/i;
  const CLOSE = /^\s*(close( dialog)?|cancel|decline|agree|i agree|accept|i accept|ok|okay|done|got it|\u00d7|\u2715|x)?\s*$/i;
  // (a tooltip's or a name's words that only say what a link or a button does)
  const DOES = new RegExp('^(opens?|view|read|show)( (the|our|these|this|terms|conditions|and|of|use|privacy|notice|policy'
    + '|link|in|a|an|new|window|tab|dialog|popup|modal))+$');
  const BLOCK = 'address, article, aside, blockquote, button, caption, dd, details, dialog, div, dl, dt, fieldset, '
    + 'figure, footer, h1, h2, h3, h4, h5, h6, header, label, legend, li, main, nav, ol, p, pre, section, summary, '
    + 'table, tbody, td, tfoot, th, thead, tr, ul';
  const LINKS = 'a, area, [role=link]';
  const CLICKS = LINKS + ', button:not([type=submit]), [role=button]';
  const href = (a) => a.getAttribute('href') ?? a.getAttribute('xlink:href') ?? '';
  const away = (a) => !/^\s*($|#|mailto:|tel:|javascript:\s*(void\s*(\(\s*0\s*\)|0))?\s*;?\s*$)/i.test(href(a));
  const opensByScript = (a) => /open\s*\(|location|fetch|innerHTML|\.src\b/.test(a.getAttribute('onclick') || '');
  // (an element's words, a line to each block and <br>; nothing collapsed: agreements.py does that)
  const words = (x) => {
    const walk = document.createTreeWalker(x, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
    let said = '', was = null;
    while (walk.nextNode()) {
      const node = walk.currentNode;
      if (node.nodeType === 1) {
        if (node.localName === 'br') said += '\n';
        else if (node.localName === 'img' && node.getAttribute('alt')) said += ' ' + node.getAttribute('alt') + ' ';
        continue;
      }
      const at = node.parentElement;
      if (at.closest('script, style, template, noscript')) continue;
      const block = at.closest(BLOCK);
      said += (block === was ? '' : '\n') + node.data;
      was = block;
    }
    return said;
  };
  // (a window the box stands in is the page it's on, not one of its documents)
  const shut = [...document.querySelectorAll(windows)].filter((d) => !d.contains(el));
  const mine = [...(el.labels || [])];
  if (!mine.length) mine.push(...(el.getAttribute('aria-labelledby') || '').split(/\s+/)
    .map((id) => id && document.getElementById(id)).filter(Boolean));
  const inMine = (x) => mine.some((l) => l.contains(x));
  const label = mine.map((l) => l.textContent).join(' ') || el.getAttribute('aria-label') || '';
  const opener = (a) => a.matches('[aria-controls], [aria-haspopup], [data-target], [data-bs-target]');

  let links = mine.flatMap((l) => [...l.querySelectorAll(CLICKS)]);
  if (!links.length) links = [(mine[0] || el).previousElementSibling, (mine[0] || el).nextElementSibling]
    .filter(Boolean).flatMap((x) => [x, ...x.querySelectorAll(CLICKS)])
    .filter((a) => a.matches(CLICKS) && (a.matches(LINKS) || opener(a) || a.textContent.search(DOC) >= 0));
  links = links.filter((a) => !/^(mailto|tel):/i.test(href(a)));
  let missing = links.length > 1 || PLACE.test(label);
  const found = new Set();
  let names = '', unlinked = label;
  const titles = (d) => [d, ...d.querySelectorAll(windows)].map((w) => w.getAttribute('aria-label'))
    .concat(d.querySelector('h1, h2, h3, h4, .modal-title')?.textContent).map(plain);
  const held = (s) => (' ' + plain(label) + ' ').includes(' ' + s + ' ');
  for (const a of links) {
    if (away(a) || opensByScript(a)) missing = true;
    let its = false;
    for (const at of [href(a), a.getAttribute('aria-controls'), a.dataset.target, a.dataset.bsTarget]) {
      const id = /^#/.test(at || '') || at === a.getAttribute('aria-controls') ? String(at || '').replace(/^#/, '') : '';
      const x = id && document.getElementById(id);
      if (!x || x.contains(el)) continue;
      if (!x.textContent.trim()) missing = true;  // (filled only once opened)
      found.add(shut.find((d) => d.contains(x)) || x);
      its = true;
    }
    // (a link that names no window: the one whose title is its very words)
    const said = plain(a.textContent);
    if (!its && said.length > 4) {
      let named = shut.filter((d) => titles(d).includes(said));
      // (a link holding only part of its window's title, the whole of which the label says)
      if (!named.length) named = shut.filter((d) => titles(d)
        .some((t) => held(t) && (' ' + t + ' ').includes(' ' + said + ' ')));
      for (const d of named) found.add(d);
    }
    names += ' ' + said;
    if (inMine(a)) unlinked = unlinked.replace(a.textContent, ' ');
  }
  // (one window: a dialog inside an element marked as one too, which has no other words)
  const bare = (x) => x.textContent.replace(/\s+/g, '');
  for (const d of [...found]) if ([...found].some((o) => o !== d && o.contains(d) && bare(o) === bare(d))) found.delete(d);
  if (links.length && found.size !== 1) missing = true;
  for (const d of found) names += ' ' + titles(d).join(' ');
  const unnamed = (unlinked.match(DOC) || []).some((w) => !links.length || !names.includes(plain(w)));
  if (unnamed && !links.length) missing = true;

  // (a logo's size at most: as drawn, as the page sizes it, or its own)
  const over = (x, unknown) => {
    const r = x.getBoundingClientRect();
    const w = r.width || parseFloat(x.getAttribute('width')) || x.naturalWidth || 0;
    const h = r.height || parseFloat(x.getAttribute('height')) || x.naturalHeight || 0;
    return w && h ? w > 200 || h > 80 : unknown;
  };
  // (words a stylesheet draws: any two letters together, an icon font's private-use characters being none)
  const drawn = (x, among) => ['::before', '::after'].some((p) => {
    const s = getComputedStyle(x, p);
    return /url\(|attr\(|["'][^"']*\p{L}{2}[^"']*["']/iu.test(s.content)
      || s.content !== 'none' && s.content !== 'normal' && s.backgroundImage.includes('url(')
      && (among || parseFloat(s.width) > 200 || parseFloat(s.height) > 80);
  });
  // (what in a window, or the label, isn't among its words)
  const unread = (x, among) => x !== el && (x.matches('iframe, frame, object, embed, canvas, video') || drawn(x, among)
    || x.matches('img') && over(x, true)
    || x.localName === 'svg' && (!!x.querySelector('text, image, foreignObject') || over(x, false))
    || getComputedStyle(x).backgroundImage.includes('url(') && (among || over(x, false))
    // (a shadow root; a closed one shows only as an element of the page's own with nothing in it)
    || !!x.shadowRoot);
  const closedOff = (x) => x.localName.includes('-') && !!customElements.get(x.localName) && !x.textContent.trim();
  if (mine.some((l) => [l, ...l.querySelectorAll('*')].some((x) => unread(x, false) || x !== el && closedOff(x))))
    missing = true;

  // (and no words drawn by an element the box or its label stands in)
  for (const from of [el, ...mine]) for (let p = from.parentElement; p; p = p.parentElement)
    if (['::before', '::after'].some((q) => {
      const s = getComputedStyle(p, q);
      return s.display !== 'none' && /["'][^"']*\p{L}{2}[^"']*["']/u.test(s.content);
    })) missing = true;

  const parts = [], markup = [], to = [];
  for (const d of found) {
    // (Oracle's window: its terms are this element, under a title and beside its buttons)
    const inner = d.querySelectorAll('div.app-dialog__content.basic-formatter');
    const body = inner.length === 1 ? inner[0] : d;
    for (const x of [d, ...d.querySelectorAll('*')]) {
      const within = body.contains(x);
      if (unread(x, within) || within && closedOff(x)) missing = true;
      if (x.matches('input:not([type=hidden]), select, textarea') && (within
        || !(x.matches('[type=button], [type=submit], [type=reset]') && CLOSE.test(x.value)))) missing = true;
      // (any picture too: the text's sum has neither it nor its words)
      if (within && x.matches('script, style, img, svg, [role=img]')) missing = true;
      if (x.matches(LINKS) && (opensByScript(x) || /^\s*javascript:/i.test(href(x)) && away(x) || !within)) missing = true;
      if (within && x.matches('a[href]'))
        to.push(typeof x.href === 'string' ? x.href : new URL(href(x), document.baseURI).href);
    }
    if (document.createTreeWalker(body, NodeFilter.SHOW_COMMENT).nextNode()) missing = true;
    // (outside the terms' element: its title, which is words of the link's, and buttons that close it or agree)
    const walk = document.createTreeWalker(d, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) {
      const at = walk.currentNode.parentElement;
      if (body.contains(at) || !walk.currentNode.data.trim() || at.closest('script, style, template')) continue;
      const button = at.closest('button, [role=button]');
      const title = at.closest('h1, h2, h3, h4, h5, h6, [role=heading], .modal-title');
      if (button ? !CLOSE.test(button.textContent) : !(title && held(plain(title.textContent))))
        missing = true;
    }
    const said = words(body);
    if (said.split(/\s+/).filter(Boolean).length < 30) missing = true;
    parts.push(said.replace(/[ \t]+/g, ' ').replace(/\n[ \n]*/g, '\n').replace(/^[ \n]+|[ \n]+$/g, ''));
    markup.push(body.outerHTML);
  }
  // (a tooltip, a name or a picture's words, on the box, its label, its link, the window or in it, that says what the
  // label and the terms don't: it is in none of the sums)
  const all = ' ' + plain(label + ' ' + parts.join(' ')) + ' ';
  for (const top of [el, ...mine, ...links, ...found]) for (const x of [top, ...top.querySelectorAll('*')])
    for (const at of ['title', 'aria-label', 'aria-description', 'alt']) {
      const s = plain(x.getAttribute(at));
      if (s && !all.includes(' ' + s + ' ') && !CLOSE.test(x.getAttribute(at)) && !DOES.test(s)) missing = true;
    }
  return {label: mine.length ? mine.map(words).join(' ') : label, windows: parts, html: markup.join(''), links: to, missing,
    part: unnamed};
}
"""

# Which of these ids' boxes are still in the page's document, drawn or not
STILL_THERE_JS = """
(ids) => ids.filter((id) => document.querySelector(`[data-ja-id="${CSS.escape(id)}"], [data-ja-gid-member="${CSS.escape(id)}"]`))
"""

# The steps of Workday's progress bar, in order, each as [its name, "completed", "current" or ""]: it says so for screen
# readers ("completed step 1 of 6", then "My Information"). Other sites' bars don't say which steps were done (Phenom's
# marks the one it's at alone; Eightfold's are the headings of one page)
STEPS_BAR_JS = r"""
() => {
  const bar = document.querySelector('[data-automation-id="progressBar"]');
  const said = (el) => ((el && el.textContent) || '').replace(/\s+/g, ' ').trim();
  return !bar ? [] : [...bar.querySelectorAll('li')].map((li) => {
    const at = li.getAttribute('data-automation-id') || '', names = [...li.querySelectorAll('label')].map(said).filter(Boolean);
    return [names.length ? names[names.length - 1] : said(li),
      at === 'progressBarCompletedStep' ? 'completed' : at === 'progressBarActiveStep' ? 'current' : ''];
  });
}
"""

# The steps still to come after the one a page's own list of steps marks as the current one (aria-current="step": Phenom's
# older form), each by its words; null where it marks none, or marks several lists
STEPS_LEFT_JS = r"""
() => {
  const said = (el) => ((el && el.textContent) || '').replace(/\s+/g, ' ').trim();
  const lists = new Map();
  for (const cur of document.querySelectorAll('[aria-current="step"]')) {
    const ITEM = 'li, [role="tab"], [role="listitem"]', item = cur.closest(ITEM);
    const list = item && item.parentElement && item.parentElement.closest('ul, ol, [role="tablist"], [role="list"]');
    if (!list || !item.getClientRects().length) continue;
    // (a carousel's items stand in boxes of their own, some twice: Phenom's)
    const all = [...list.querySelectorAll(ITEM)].filter((el) => said(el) && !el.closest('.slick-cloned')
      && !(el.parentElement.closest(ITEM) && list.contains(el.parentElement.closest(ITEM))));
    lists.set(list, all.slice(all.indexOf(item) + 1).map(said));
  }
  return lists.size === 1 ? [...lists.values()][0] : null;
}
"""

# What an attestation's gate reads of its page, failing closed (the fifth review of fix-accept-gates): `visible`, the
# page's drawn words (innerText); `hidden`, every other word the person can see or open, one line for each text node
# (those not drawn, in a closed <details>, a collapsed or content-visibility: hidden box; all of an open shadow root's;
# a <textarea>'s value and a read-only or disabled text box's; a title, alt or aria-label of four words or more);
# `refuse`, why the page can't be read whole (a closed shadow root, a <canvas>, a frame, ::before/::after words, more
# elements than it reads), else null. Iterative, with no recursion to run out of
GATE_READ_JS = r"""
() => {
  const SKIP = 'script, style, template, noscript, select, option, datalist';
  const out = { visible: document.body ? document.body.innerText : '', hidden: [], refuse: null };
  if (!document.body) return out;
  const said = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const shownEl = (el) => (el.checkVisibility ? el.checkVisibility({ checkVisibilityCSS: true })
    : el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden');
  const range = document.createRange();
  const roots = [document.body];
  let elements = 0;
  while (roots.length && !out.refuse) {
    const root = roots.pop();
    const inShadow = root instanceof ShadowRoot;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n && !out.refuse; n = walker.nextNode()) {
      if (n.nodeType === Node.TEXT_NODE) {
        const parent = n.parentElement;
        if (!parent || parent.closest(SKIP)) continue;
        const t = said(n.textContent);
        if (!t) continue;
        range.selectNodeContents(n);
        // (drawn: boxed, its element shown, not in a content-visibility: hidden box, and in its element's drawn words)
        const drawn = range.getClientRects().length > 0 && shownEl(parent)
          && getComputedStyle(parent).contentVisibility !== 'hidden' && said(parent.innerText).includes(t);
        if (inShadow || !drawn || parent.closest('svg')) out.hidden.push(t);
        continue;
      }
      const el = n;
      if (++elements > 20000) { out.refuse = 'too many elements'; break; }
      const tag = el.tagName.toLowerCase();
      if (tag === 'canvas') out.refuse = 'a canvas';
      else if (tag === 'iframe' || tag === 'frame' || tag === 'object' || tag === 'embed') out.refuse = 'a frame';
      if (out.refuse) break;
      if (el.shadowRoot) roots.push(el.shadowRoot);
      else if (tag.includes('-')) {
        const r = el.getBoundingClientRect();
        if (r.width > 0 && r.height > 0) { out.refuse = 'a closed shadow root'; break; }
      }
      for (const pseudo of ['::before', '::after']) {
        const content = getComputedStyle(el, pseudo).content;
        if (content && !/^(none|normal)$/.test(content) && /[A-Za-z]{2,}/.test(content.replace(/^(?:counter|attr|url)\(.*\)$/, ''))) {
          out.refuse = 'words in ' + pseudo; break;
        }
      }
      if (out.refuse) break;
      if (tag === 'textarea' && said(el.value)) out.hidden.push(said(el.value));
      if (tag === 'input' && /^(|text|search|email|url|tel)$/i.test(el.getAttribute('type') || '')
          && (el.readOnly || el.disabled) && said(el.value)) out.hidden.push(said(el.value));
      for (const attr of ['title', 'alt', 'aria-label']) {
        const t = said(el.getAttribute(attr));
        if (t.split(' ').length >= 4) out.hidden.push(t);
      }
    }
  }
  out.hidden = out.hidden.join('\n');
  return out;
}
"""

# Numbered entry headings ("Work Experience 2"), how many of those have no boxes drawn yet, and
# the Add buttons that create more.
ENTRIES_JS = r"""
(arg) => {
  // [kind pattern, the frame's id prefix ("f2-" in a frame, "" on the page): an Add button's id says its frame, as every
  // other id the form reader gives does (the review of 0.3.186)]
  const [kindPattern, prefix] = Array.isArray(arg) ? arg : [arg, ''];
  const kind = new RegExp(kindPattern, 'i');
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const txt = (el) => clean(el ? (el.innerText || el.textContent || '') : '');
  const visible = (el) => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const follows = (a, b) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
  const numbered = Array.from(document.querySelectorAll('h1, h2, h3, h4, h5, h6, legend, [role="heading"]'))
    .filter((h) => visible(h) && kind.test(txt(h)) && /\b\d+\s*$/.test(txt(h)));
  // and blocks with no heading that a form region's aria-label numbers (UKG Pro's "Work Experience 2": Desert
  // Financial's, run 55, where a block was added on every pass), each once
  const key = (t) => t.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();  // ("WORK EXPERIENCE #2" is "Work Experience 2")
  const named = new Set(numbered.map((h) => key(txt(h))));
  const regions = Array.from(document.querySelectorAll('[role="form"][aria-label]')).filter((r) => {
    const t = clean(r.getAttribute('aria-label'));
    return visible(r) && kind.test(t) && /\b\d+\s*$/.test(t) && !named.has(key(t)) && !numbered.some((h) => r.contains(h));
  });
  // and UKG Pro's saved rows, each with its own pencil "Edit Experience Item 1" and no box (Desert Financial's, Nikon's
  // and UCT's, run 56: the resume's job not counted, one added and asked of the person, and the job in twice): each
  // number once, its row shown (an open row's own Edit is hidden while its editor is), and none a region counted above
  const items = new Set();
  for (const b of document.querySelectorAll('button, [role="button"]')) {
    const t = clean(b.getAttribute('aria-label') || txt(b));
    const m = /^edit\b(.*)\bitem\s*(\d+)$/i.exec(t);
    const row = b.closest('li') || b;
    if (!m || !kind.test(m[1]) || /volunteer|military/i.test(m[1]) || !(visible(b) || visible(row))
        || regions.some((r) => r.contains(b))) continue;  // (a volunteer or military row is no job's)
    items.add(m[2]);
  }
  // and blocks with no heading nor region, each with its own "Remove experience" (Panera Bread's Phenom, live Dec 14:
  // none counted, a block added on every pass): one block a shown Remove or Delete that names its kind and nothing
  // else (never a skill's "Remove Customer Service Experience" nor a dialog's confirming one), where the counts above
  // see fewer (Workday's numbered blocks have their own Delete each: never counted twice)
  const whole = new RegExp('^(?:remove|delete)(?: this)? (?:' + kindPattern + ')(?: \\d+| item)?$', 'i');
  const removes = Array.from(document.querySelectorAll('button, [role="button"]')).filter((b) => {
    return whole.test(clean(b.getAttribute('aria-label') || txt(b))) && visible(b)
      && !b.closest('[role="dialog"], [role="alertdialog"], dialog');
  }).length;
  // (Phenom's rows alone are counted by their boxes, and its Add buttons told apart by the section each is in)
  /*PHENOM*/
  /*ROW_WORDS*/
  /*BOX_NAME*/
  const headings = Array.from(document.querySelectorAll('h1, h2, h3, h4, h5, h6, legend, [role="heading"]'))
    .filter(visible);
  // what a box or button is under: the legends and names of the groups round it, and the last heading before it
  const sectionSays = (el) => {
    const said = [];
    for (let n = el.parentElement; n && n !== document.body; n = n.parentElement) {
      if (n.tagName === 'FIELDSET') {
        const legend = n.querySelector(':scope > legend');
        said.push(camelSpaced(n.id), legend ? camelSpaced(txt(legend)) : '');
      }
      if (/^(group|region|form)$/.test(n.getAttribute('role') || '')) said.push(n.getAttribute('aria-label') || '');
    }
    let last = null;
    for (const h of headings) if (follows(h, el) && !el.contains(h) && !rowNote(txt(h))) last = h;
    if (last) said.push(camelSpaced(txt(last)));
    return said.filter(Boolean).join(' / ');
  };
  const schooling = kind.test('education');
  const shownBoxes = !PHENOM ? [] : Array.from(document.querySelectorAll('input:not([type="hidden"]):not([type="checkbox"])'
    + ':not([type="radio"]):not([type="file"]):not([type="button"]):not([type="submit"]), select, textarea, '
    + '[role="combobox"], button[aria-haspopup="listbox"]'))
    .filter((b) => visible(b) && !rowExcluded(sectionSays(b)));
  // (never a list that asks a bare "Title", the person's own Mr or Ms; and never a read-only box, as the "Position"
  // applied for is shown)
  const typedIn = (b) => b.tagName === 'INPUT' && b.getAttribute('role') !== 'combobox';
  const rowInputs = (says, listed) => shownBoxes.filter((b) => !b.readOnly && !b.disabled
    && (typedIn(b) ? says : listed)(boxName(b)));
  // a row is the smallest box holding its one employer (or school) and its title (or degree): a lone "Company" under
  // the person's details is no job's
  const rowsWith = (anchors, partners) => {
    const rows = new Set();
    for (const a of anchors) {
      let n = a.parentElement;
      while (n && n !== document.body && !partners.some((p) => n.contains(p))) n = n.parentElement;
      if (n && anchors.filter((x) => n.contains(x)).length === 1 && partners.some((p) => n.contains(p))) rows.add(n);
    }
    // (never a reference's or a relative's, under a line that is no heading)
    return [...rows].filter((n) => !rowOthers(n, [...rows])).length;
  };
  const rows = schooling
    ? rowsWith(shownBoxes.filter((b) => b.tagName !== 'TEXTAREA' && ROW_SCHOOL.test(boxName(b))),
               shownBoxes.filter((b) => /degree|major|field of study|graduat/i.test(boxName(b))))
    : rowsWith(rowInputs((t) => ROW_EMPLOYER.test(t), (t) => ROW_EMPLOYER.test(t)),
               rowInputs((t) => ROW_TITLE.test(t), ROW_LISTED_TITLE));
  // and how many boxes say anything of the kind at all, for a press that drew none (add_entries)
  const LOOSE = schooling ? /\b(?:school|university|college|institution|degree|program)\b/i
    : /\b(?:employer|company|job|position|title|organi[sz]ation)\b/i;
  const own = shownBoxes.filter((b) => LOOSE.test(boxName(b))).length;
  // (numbered blocks say how many there are: a box outside them is never counted beside them)
  const counted = numbered.length + regions.length + items.size;
  const entries = Math.max(counted, removes, counted ? 0 : rows);
  // Workday draws a new block's heading first and its boxes a moment later: a block's boxes are
  // the ones after its heading, before the next heading
  const marks = Array.from(document.querySelectorAll('h1, h2, h3, h4, h5, h6, [role="heading"]')).filter(visible);
  const boxes = Array.from(document.querySelectorAll('input:not([type="hidden"]), select, textarea, [role="combobox"], '
    + 'button[aria-haspopup="listbox"]')).filter(visible);
  const empty = numbered.filter((h) => {
    const next = marks.find((m) => m !== h && !h.contains(m) && follows(h, m));
    return !boxes.some((b) => follows(h, b) && !(next && follows(next, b)));
  }).length + regions.filter((r) => !boxes.some((b) => r.contains(b))).length;
  const buttons = [], left = [];
  const OTHER_KIND = schooling ? /\b(?:experience|employment|employer|jobs?|work history)\b/i
    : /\b(?:education\w*|schools?|college|university|degree)\b/i;
  for (const b of document.querySelectorAll('button, [role="button"]')) {
    if (!visible(b)) continue;
    const label = clean(txt(b) + ' ' + (b.getAttribute('aria-label') || ''));
    if (!/^add\b/i.test(txt(b)) && !/^add\b/i.test(b.getAttribute('aria-label') || '')) continue;
    // What is this button adding? Its own label, else the nearest heading above it.
    let context = label;
    if (!kind.test(context)) {
      for (let node = b.parentElement, d = 0; node && d < 6; node = node.parentElement, d++) {
        const h = [...node.querySelectorAll('h1, h2, h3, h4, h5, legend, [role="heading"]')]
          .find((x) => !PHENOM || !rowNote(txt(x)));
        if (h) { context += ' ' + txt(h); break; }  // nearest section only
      }
    }
    // never another section's Add, whatever word its heading shares with the kind ("Gaps in Employment": the
    // Venetian's, pressed on 14 passes), nor a languages' or a skills' one. A button that names the kind itself is
    // the kind's under a shared "Work history and skills" heading, never under gaps, volunteering or references
    const around = PHENOM ? unbracketed(sectionSays(b) + ' / ' + camelSpaced(b.id)) : '';
    const names = kind.test(label);
    if (PHENOM && (ADD_NOT.test(camelSpaced(label)) || ROW_GAPS.test(around))) continue;
    // (nor a school's Add for a job, or a job's for a school: a form with all the jobs it takes has no Add of theirs)
    if (PHENOM && !names && (OTHER_KIND.test(camelSpaced(label)) || OTHER_KIND.test(around) && !kind.test(around))) continue;
    // (a heading that names work experience or education is the kind's; else a button naming the kind passes unless
    // the section is references' or volunteering's outright, and a plain "Add" unless it names another thing)
    if (PHENOM && !rowNames(around) && (names ? /\b(?:references?|referee|volunteer\w*)\b/i.test(around)
        : ROW_NOT.test(around) || ADD_NOT.test(around))) {
      if (kind.test(context)) left.push(clean(sectionSays(b)).slice(0, 80));  // (said on the job's card)
      continue;
    }
    if (kind.test(context)) {
      if (!/^[\w.:-]{1,80}$/.test(b.getAttribute('data-ja-id') || '')) {
        window.__jaCounter = (window.__jaCounter || 0) + 1;
        b.setAttribute('data-ja-id', prefix + 'add' + window.__jaCounter);
      }
      buttons.push({ id: b.getAttribute('data-ja-id'), text: txt(b),
        ...(PHENOM ? { where: clean(sectionSays(b)) + ' | ' + label,
                       names: names && !/\b(?:documents?|files?|attachments?)\b/i.test(label) } : {}) });
    }
  }
  // (one that names the kind itself is pressed before a plain "Add" further down, as under "Employment Documents":
  // the last is the one pressed)
  if (PHENOM) buttons.sort((a, b) => a.names - b.names);
  return { entries, empty, buttons, boxes: boxes.length, ...(PHENOM ? { phenom: true, left, own } : {}) };
}
""".replace("/*PHENOM*/", PHENOM_JS).replace("/*ROW_WORDS*/", ROW_WORDS_JS).replace("/*BOX_NAME*/", BOX_NAME_JS)

# The sections of a step that offer to add a job or a school by a button ("Add Experience" under "Experience"), each: its
# kind ("work", "education"), the button's words, its heading, the words the section shows between that heading and the
# next, and whether a box, or an entry's own Edit or Delete, stands there (Browser.entry_sections). A plain "Add" is the
# kind's only under a heading that says the kind and nothing else
ENTRY_SECTIONS_JS = r"""
() => {
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const shown = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const said = (el) => clean(el.innerText || el.textContent);
  const follows = (a, b) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
  const ADD = /^\W*add\b/i;
  const OTHER = /\b(?:volunteer\w*|military|references?|skills?|licen[cs]es?|certificat\w*|languages?|gaps?|alerts?|documents?|files?|favou?rites?|cart|list)\b/i;
  const KINDS = {
    work: [/\b(?:experience|employment|employer|jobs?|work history|position)\b/i,
           /^(?:my |your )?(?:(?:work|professional|employment|job) )?(?:experience|history|employment)$/i],
    education: [/\b(?:education|schools?|degrees?|college)\b/i, /^(?:my |your )?education(?:al)?(?: history| background)?$/i],
  };
  const heads = [...document.querySelectorAll('h1, h2, h3, h4, h5, h6, legend, [role="heading"]')].filter((h) => shown(h) && said(h));
  const level = (h) => Number(h.getAttribute('aria-level') || (/^H(\d)$/.exec(h.tagName) || [])[1] || 3);
  const buttons = [...document.querySelectorAll('button, [role="button"], a')].filter(shown);
  const name = (b) => said(b) || clean(b.getAttribute('aria-label'));
  const adds = buttons.filter((b) => ADD.test(name(b)));
  const out = [];
  for (const b of adds) {
    for (const [kind, [names, section]] of Object.entries(KINDS)) {
      const words = name(b), before = heads.filter((h) => follows(h, b) && !h.contains(b));
      const heading = before.filter((h) => section.test(said(h).replace(/[\s*:]+$/, ''))).pop();
      const own = names.test(words) && !OTHER.test(words);
      const plain = /^\W*add(?: another| new| more)?\W*$/i.test(words) && heading && heading === before[before.length - 1];
      if (!own && !plain) continue;
      if (own && before.length && OTHER.test(said(before[before.length - 1])) && !section.test(said(before[before.length - 1]))) continue;
      // (from its heading, or the last mark above it, to the next section's)
      const top = heading || before.filter((h) => level(h) <= 3).pop() || null;
      const end = heads.find((h) => follows(b, h) && (!top || level(h) <= level(top))) || null;
      const others = adds.filter((a) => a !== b && name(a) !== words && (!top || follows(top, a)));
      const start = others.filter((a) => follows(a, b)).pop() || top;
      const stop = others.find((a) => follows(b, a) && (!end || follows(a, end))) || end;
      const inside = (el) => (!start || follows(start, el) && !start.contains(el))
        && (!stop || follows(el, stop) && !el.contains(stop));
      const lines = [], walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      for (let n = walker.nextNode(); n; n = walker.nextNode()) {
        const at = n.parentElement;
        if (clean(n.textContent) && at && !at.closest('script, style, template, option') && shown(at) && inside(n)
            && !b.contains(n)) lines.push(clean(n.textContent));
      }
      const boxes = [...document.querySelectorAll('input, select, textarea, [role="combobox"], [role="textbox"]')].some((x) => shown(x)
        && inside(x) && !/^(?:hidden|checkbox|radio|file|button|submit)$/.test(x.type || ''));
      const edits = buttons.some((x) => x !== b && inside(x)
        && [name(x), x.getAttribute('aria-label'), x.title].some((t) => /^\W*(?:edit|delete|remove)\b/i.test(clean(t))));
      out.push({ kind, button: words, heading: heading ? said(heading) : '', words: lines.join('\n'), filled: boxes || edits });
    }
  }
  return out;
}
"""

# The boxes of the page on show and its Delete or Remove buttons, counted before an Add is pressed and after
ROW_COUNT_JS = r"""
  const rowShown = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const rowBoxes = () => Array.from(document.querySelectorAll('input:not([type="hidden"]):not([type="button"])'
    + ':not([type="submit"]), select, textarea, [role="combobox"], button[aria-haspopup="listbox"]')).filter(rowShown);
  const rowDeletes = () => Array.from(document.querySelectorAll('button, [role="button"]')).filter((b) => rowShown(b)
    && /^(?:delete|remove)\b/i.test((b.innerText || b.textContent || '').trim() || b.getAttribute('aria-label') || ''));
"""

# Before an Add is pressed (add_entries, in browser_blocks.py): the numbered block headings of its kind on the page
# now are marked as had, and the first new one drawn after the press is marked as the desk's own (data-ja-added). The
# account's saved block drawn late beside it (Hitachi High-Tech America's Workday, run 92) is never taken for it: only
# a block so marked is ever deleted again (pipeline._drop_added_extra). A list drawn again from scratch loses the
# marks: then nothing is.
ADD_WATCH_JS = r"""
(kindPattern) => {
  const kind = new RegExp(kindPattern, 'i');
  const SEL = 'h1, h2, h3, h4, h5, h6, legend, [role="heading"]';
  const txt = (el) => (el.textContent || '').replace(/\s+/g, ' ').trim();
  const numbered = (el) => el.matches(SEL) && kind.test(txt(el)) && /\b\d+\s*$/.test(txt(el));
  document.querySelectorAll(SEL).forEach((h) => { if (numbered(h)) h.setAttribute('data-ja-had', '1'); });
  // the boxes and buttons there now, so a row this press draws is told apart (ADDED_ROW_JS), and how many there are
  // (a list drawn again from scratch has all new ones, and no more of them)
  /*PHENOM*/
  /*ROW_COUNT*/
  if (PHENOM) {
    document.querySelectorAll('input, select, textarea, [role="combobox"], button, [role="button"]')
      .forEach((el) => el.setAttribute('data-ja-before', '1'));
    window.__jaRows = { boxes: rowBoxes().length, deletes: rowDeletes().length };
  }
  if (window.__jaAddWatch) window.__jaAddWatch.disconnect();
  const watch = new MutationObserver((records) => {
    for (const r of records) {
      for (const n of r.addedNodes) {
        if (n.nodeType !== 1) continue;
        const drawn = [n, ...n.querySelectorAll(SEL)].find((h) => numbered(h) && !h.hasAttribute('data-ja-had'));
        if (drawn) {
          drawn.setAttribute('data-ja-added', '1');
          watch.disconnect();
          window.__jaAddWatch = null;
          return;
        }
      }
    }
  });
  watch.observe(document.body, { childList: true, subtree: true });
  window.__jaAddWatch = watch;
}
""".replace("/*PHENOM*/", PHENOM_JS).replace("/*ROW_COUNT*/", ROW_COUNT_JS)

# The watch above stopped (add_entries done), and the headings of the blocks so marked as they read now.
ADD_UNWATCH_JS = r"""
() => { if (window.__jaAddWatch) { window.__jaAddWatch.disconnect(); window.__jaAddWatch = null; } }
"""
ADDED_BLOCKS_JS = r"""
() => [...document.querySelectorAll('[data-ja-added]')].filter((h) => h.getClientRects().length > 0)
  .map((h) => (h.textContent || '').replace(/\s+/g, ' ').trim())
"""

# The row a press of Add drew that holds nothing of the kind (add_entries): its boxes, and its own Delete where that
# is sure, so an empty row can be taken out again. `null` where the press added no box. `kind` where a box of it says
# something of the kind, or has no name that can be read: such a row is never deleted. `filled` where any of them holds
# something; `id` only where the page has one more Delete than before, reading Delete or Remove alone (or of a row, item,
# entry, job or school: "Remove Education: 2"), standing with all the new boxes and apart from every box that was there before.
ADDED_ROW_JS = r"""
([prefix, schooling]) => {
  /*ROW_WORDS*/
  /*BOX_NAME*/
  /*ROW_COUNT*/
  const all = rowBoxes();
  const boxes = all.filter((b) => !b.hasAttribute('data-ja-before'));
  const was = window.__jaRows || { boxes: 0, deletes: 0 };
  if (!boxes.length || all.length <= was.boxes) return null;
  const holds = (b) => {
    if (/^(checkbox|radio)$/.test(b.type || '')) return b.checked;
    if (b.tagName === 'SELECT') return b.selectedIndex > 0 && b.value !== '';
    if (b.tagName === 'INPUT' || b.tagName === 'TEXTAREA') return (b.value || '').trim() !== '';
    const shown = (b.innerText || b.textContent || '').trim();  // (a list drawn as a box or button showing its choice)
    return shown !== '' && !/^(?:-+ ?)?(?:please )?(?:select|choose)\b|^-+$/i.test(shown);
  };
  const LOOSE = schooling ? /\b(?:school|university|college|institution|degree|program)\b/i
    : /\b(?:employer|company|job|position|title|organi[sz]ation)\b/i;
  const names = boxes.filter((b) => !/^(checkbox|radio)$/.test(b.type || '')).map(boxName);
  const before = all.filter((b) => b.hasAttribute('data-ja-before'));
  const deletes = rowDeletes();
  const mine = deletes.filter((b) => {
    if (b.hasAttribute('data-ja-before') || b.closest('[role="dialog"], [role="alertdialog"], dialog')) return false;
    const said = [b.innerText || b.textContent || '', b.getAttribute('aria-label') || ''].map((t) => t.trim())
      .filter(Boolean);
    if (!said.every((t) => /^(?:delete|remove)(?: this)?(?: (?:row|item|entry|education|school|(?:work )?experience|employment|job))?(?:[ :#]+\d+)?$/i.test(t))) return false;
    let n = b.parentElement;
    while (n && !boxes.every((x) => n.contains(x))) n = n.parentElement;
    return !!n && n !== document.body && !before.some((x) => n.contains(x));
  });
  let id = '';
  if (mine.length === 1 && deletes.length === was.deletes + 1 && boxes.length === all.length - was.boxes) {
    window.__jaCounter = (window.__jaCounter || 0) + 1;
    id = prefix + 'row' + window.__jaCounter;
    mine[0].setAttribute('data-ja-id', id);
  }
  return { boxes: boxes.length, filled: boxes.some(holds), kind: names.some((n) => !n || LOOSE.test(n)), id };
}
""".replace("/*ROW_WORDS*/", ROW_WORDS_JS).replace("/*BOX_NAME*/", BOX_NAME_JS).replace("/*ROW_COUNT*/", ROW_COUNT_JS)

# Facts click() needs about an element before deciding whether it may press it.
ELEMENT_INFO_JS = r"""
(el) => {
  /*SIGN_IN_FORM*/
  /*PHENOM*/
  /*PHFF*/
  const BOX = '[id*="cookie" i], [class*="cookie" i], [aria-label*="cookie" i], [id*="consent" i], '
    + '[class*="consent" i], [id*="onetrust" i], [class*="onetrust" i], [id*="cybot" i], [id*="gdpr" i], [id*="truste" i]';
  const names = (n) => `${n.id || ''} ${typeof n.className === 'string' ? n.className : ''} ${n.getAttribute('aria-label') || ''}`;
  const named = (n) => /cookie|onetrust|cybot|truste|gdpr/i.test(names(n));
  const words = (n) => (n.innerText || n.textContent || n.value || n.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
  const under = el.getAttribute('role') === 'button' && !(el.innerText || el.textContent || '').trim() && el.nextElementSibling;
  const covers = under && under.matches('button[aria-hidden="true"]') && (under.innerText || under.textContent || '').trim() ? under : null;
  const page = (n) => n === document.body || n === document.documentElement;
  // the whole banner: the outermost cookie/consent box around it (OneTrust's accept button is
  // a box of its own by its id, inside the banner holding its "Reject All")
  // (or a banner known by its words alone: a dialog, or a box fixed to the page, named nothing, whose opening words
  // speak of cookies, short, with no box to fill in: the review of Oct 15, narrowed by its review)
  const spoken = (n) => {
    const t = (n.innerText || n.textContent || '').replace(/\s+/g, ' ').trim();
    return t.length < 800 && /cookie/i.test(t.slice(0, 40))
      && !n.querySelector('input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"]):not([type="button"]):not([type="submit"]), select, textarea');
  };
  const spokenBox = (n) => {
    for (; n && !page(n); n = n.parentElement) {
      const p = getComputedStyle(n).position;
      if ((p === 'fixed' || p === 'sticky' || n.matches('[role="dialog"], [role="alertdialog"], dialog[open]')) && spoken(n)) return n;
    }
    return null;
  };
  const near = el.closest(BOX) || spokenBox(el);
  let banner = null;
  for (let n = near; n && !page(n); n = n.parentElement && n.parentElement.closest(BOX)) banner = n;
  // a "consent" box only when it speaks of cookies, not an application's own consent step
  const cookie = !!banner && (named(near) || /cookie/i.test(near.innerText || '') || named(banner));
  const shown = (n) => n.getClientRects().length > 0 && getComputedStyle(n).visibility !== 'hidden';
  const top = cookie ? document.elementFromPoint(innerWidth / 2, innerHeight / 2) : null;
  const over = top && top.closest(BOX);
  return {
    // (Workday's cover over a hidden button reads as the button it covers, as EXTRACT_JS reads it)
    label: (covers ? words(covers)
      : [el.innerText || el.textContent || el.value || '', el.getAttribute('aria-label') || ''].join(' ')).replace(/\s+/g, ' ').trim(),
    // its words as the page script reads them: an icon-only button's are its aria-label
    text: covers ? words(covers) : words(el),
    formSubmit: el.type === 'submit' && !!formOf(el),
    // in a cookie banner (OneTrust, Cookiebot, TrustArc and the like)
    cookie,
    // the banner's buttons (is there a way to decline?), and whether it covers the page's middle
    cookieButtons: cookie ? [...banner.querySelectorAll('button, [role="button"], input[type="submit"], input[type="button"], a[href]')]
      .filter(shown).map(words).filter((t) => t && t.length <= 60).slice(0, 20) : [],
    cookieBlocking: !!top && (banner.contains(top) || (!!over && !page(over) && named(over))),
    // what its form has to fill in, where it can be seen
    formFields: formOf(el) ? [...formOf(el).elements].filter((e) => /^(INPUT|SELECT|TEXTAREA)$/.test(e.tagName)
      && !/^(hidden|submit|button|image|reset)$/i.test(e.type || '') && e.getClientRects().length > 0).length : 0,
    // a sign-in form's own button, whatever it reads ("Submit"): it sends the sign-in, nothing more
    signInForm: signInForm(el),
    // the button of a step of Phenom's newer form that no other step is sure to follow: it sends the application
    sends: phffSends(el),
  };
}
""".replace("/*SIGN_IN_FORM*/", SIGN_IN_FORM_JS).replace("/*PHENOM*/", PHENOM_JS).replace("/*PHFF*/", PHFF_JS)

# A press on a button waits for whatever is over it to go, and a page that keeps one button for all its steps may have
# made it another by then: "Continue", its step being saved under a cover, became "Submit application" as the cover went,
# and the press sent the application. So the press is judged once more, in the page, as it lands, by what the button was
# (`was.info`: ELEMENT_INFO_JS, its words by their letters alone, so a spinner or a count in them is no change, nor are
# words that say more of the same step as the pointer comes over it), and by the step it was read on (`was.step`:
# STEP_JS), as a page may give each step a button of the same words: "Continue", the next step's.
# PRESS_ONLY_AS_JS takes a press on it back where it's that no more, until off(), which says whether it did; CLICK_AS_JS
# presses it itself, only where it's as it was
_AS_IT_WAS_JS = r"""
  const about = /*INFO*/;
  /*STEP*/
  const letters = (t) => String(t || '').toLowerCase().replace(/[^\p{L}]+/gu, ' ').trim();
  const MORE = /^(?: (?:to|the|on|go|next|step|page|section|save|and|continue|your|progress))*$/;
  const grown = (now, then) => now === then || !!then && now.startsWith(then) && MORE.test(now.slice(then.length));
  const same = () => {
    const now = about(el), then = was.info;
    return grown(letters(now.text), letters(then.text)) && grown(letters(now.label), letters(then.label))
      && !!now.formSubmit === !!then.formSubmit && (now.sends || '') === (then.sends || '')
      && !(was.step && anotherStep(was.step, stepOf()));
  };
""".replace("/*INFO*/", ELEMENT_INFO_JS.strip()).replace("/*STEP*/", STEP_JS)
STEP_READ_JS = "() => {" + STEP_JS + "return stepOf(); }"
PRESS_ONLY_AS_JS = "(el, was) => {" + _AS_IT_WAS_JS + r"""
  const w = el.ownerDocument.defaultView, all = ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'];
  let judged = false, refused = false, landed = false, label = null;
  const judge = (e) => {
    if (landed && e.isTrusted && label && label.control === e.target) { label = null; return; }  // (the label's own)
    if (landed && e.isTrusted) {  // (one press of it went through, the desk's or the person's: never a second)
      if (e.composedPath().includes(el)) { e.stopImmediatePropagation(); e.preventDefault(); }
      return;
    }
    if (!judged) {
      const on = e.composedPath().includes(el);
      if (!on && el.isConnected) return;
      judged = true;
      refused = !on || !same();
    }
    if (refused) { e.stopImmediatePropagation(); e.preventDefault(); }
    else if (e.type === 'click' && e.isTrusted) {
      landed = true;
      label = e.composedPath().find((n) => n.localName === 'label' && n.control !== e.target) || null;
    }
  };
  for (const t of all) w.addEventListener(t, judge, true);
  return { off: () => { for (const t of all) w.removeEventListener(t, judge, true); return refused; },
           landed: () => landed };
}
"""
PRESS_ONCE_JS = r"""(el) => {
  const w = el.ownerDocument.defaultView, all = ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'];
  let landed = false, label = null;
  const judge = (e) => {
    if (!e.isTrusted || !e.composedPath().includes(el)) return;
    if (landed && label && label.control === e.target) { label = null; return; }  // (the label's own click on it)
    if (landed) { e.stopImmediatePropagation(); e.preventDefault(); } else if (e.type === 'click') {
      landed = true;
      label = e.composedPath().find((n) => n.localName === 'label' && n.control !== e.target) || null;
    }
  };
  for (const t of all) w.addEventListener(t, judge, true);
  return { off: () => { for (const t of all) w.removeEventListener(t, judge, true); } };
}"""
CLICK_AS_JS = "(el, was) => {" + _AS_IT_WAS_JS + "if (!same()) return false; el.click(); return true; }"

# Is something else drawn on top of this element's centre?
COVERED_JS = r"""
(el) => {
  el.scrollIntoView({ block: 'center', inline: 'nearest' });
  const r = el.getBoundingClientRect();
  if (!r.width || !r.height) return true;
  const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  return !(top && (top === el || el.contains(top)));
}
"""

# Is that something a CAPTCHA (its frame, or a block that holds one), of any size? Never reCAPTCHA's own badge, which
# checks nothing by itself
CAPTCHA_OVER_JS = r"""
(el) => {
  const r = el.getBoundingClientRect(), top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  if (!top || el.contains(top) || top.contains(el)) return false;
  const one = (f) => /hcaptcha\.com|recaptcha|challenges\.cloudflare\.com|captcha-delivery\.com/i.test(f.getAttribute('src') || '')
    || /captcha|datadome/i.test(f.getAttribute('title') || '');
  for (let n = top; n && !n.contains(el); n = n.parentElement) {
    if (n.closest('.grecaptcha-badge')) return false;
    if ((n.localName === 'iframe' ? [n] : [...n.querySelectorAll('iframe')]).some(one)) return true;
  }
  return false;
}
"""

# The resume's file boxes, each with the file sent into it (by the desk, or one that reads a value) and the hidden
# fields beside it that the page keeps the upload in (EMD's Phenom: #isResume, #resumeBucketId, #resumeFileSize,
# #resumeName, #resumePath). The body of the scripts below: `uploads`, and `filled` for a hidden field with a value
_RESUME_UPLOADS = r"""
  const named = /resume|(^|[_-])cv([_-]|$)/i;
  // (only the fields an upload is kept in: a save-for-later's "resumeToken" isn't one, the review of 0.3.136's)
  const kept_in = /resume.?(?:path|name|file|size|bucket|relative|url|id)|^isresume$/i;
  const hidden = Array.from(document.querySelectorAll('input[type="hidden"]'))
    .filter((el) => kept_in.test(el.id || '') || kept_in.test(el.name || ''));
  // (the resume's own file box, and the hidden fields beside it: its form's, or within a few levels of it; not a
  // cover letter's box, nor a "resumeToken" of a save-for-later elsewhere on the page: the review of note 28)
  const near = (box, el) => {
    if (box.form) return box.form === el.form;
    for (let n = box.parentElement, d = 0; n && d < 6; n = n.parentElement, d++) if (n.contains(el)) return true;
    // (a box outside every form, on a page with one: that form's are its fields, EMD's as it is, run 49)
    return !!el.form && document.forms.length === 1;
  };
  // a box that names nothing itself: the words of its own block ("Your resume/CV is required", its "Upload
  // Resume/CV": EMD's, run 49), the nearest that says anything, and only a short one
  const block = (box) => {
    for (let n = box.parentElement, d = 0; n && d < 4; n = n.parentElement, d++) {
      const t = (n.innerText || n.textContent || '').trim();
      if (t.length > 400) break;
      if (t) return t;
    }
    return '';
  };
  const filled = (el) => !!(el.value || '').trim();
  const uploads = [];
  for (const box of document.querySelectorAll('input[type="file"]')) {
    const file = box.__jaUploaded ? String(box.__jaUploaded) : (box.files && box.files.length ? box.files[0].name : '');
    const said = [box.id, box.name, box.getAttribute('aria-label') || '',
                  ...Array.from(box.labels || []).map((l) => l.textContent || '')].join(' ').trim();
    const words = said || block(box);
    if (!file || !named.test(words) || !said && /cover letter|transcript|other documents?|additional/i.test(words)) continue;
    uploads.push({box, file, kept: hidden.filter((el) => near(box, el))});
  }
"""

# A resume the page shows as uploaded (the file's name, a Delete link) though the hidden fields it keeps the upload
# in stayed empty (EMD's Phenom, issue #112, note 28: #isResume, #resumeBucketId, #resumeFileSize, #resumeName and
# #resumePath all empty, so Next did nothing and said nothing). Two or more hidden fields named for the resume, every
# one empty, and a file sent into a file box of the page (by the desk, or one that reads a value): the file's name.
UPLOAD_NOT_KEPT_JS = "() => {" + _RESUME_UPLOADS + r"""
  const unkept = uploads.find((u) => u.kept.length >= 2 && !u.kept.some(filled));
  return unkept ? unkept.file : '';
}
"""

# A resume the site says it didn't take (NOT_TAKEN_JS): its words, and the file's name where the desk put it in ("" for
# the person's own); null for none
RESUME_REFUSED_JS = "() => {" + PHENOM_JS + NOT_TAKEN_JS + r"""
  const box = [...document.querySelectorAll('input[type="file"]')].find((x) => notTaken(x));
  return box ? [notTaken(box), box.__jaUploaded ? String(box.__jaUploaded) : ''] : null;
}
"""

# Whether the file `name` is in a resume box and kept by the page (UPLOAD_NOT_KEPT_JS's fields beside it have a
# value): "kept", "not kept", or "" when no resume box holds it
UPLOAD_STATE_JS = "(name) => {" + _RESUME_UPLOADS + r"""
  const mine = uploads.filter((u) => u.file === name && u.kept.length >= 2);
  if (!mine.length) return '';
  return mine.some((u) => u.kept.some(filled)) ? 'kept' : 'not kept';
}
"""

# The Delete beside a file the page shows as uploaded but never kept (UPLOAD_NOT_KEPT_JS: EMD's Phenom, runs 53 to 64),
# for the file to go up again. Only a file the desk sent itself (a box it gave the file to: never one the person
# chose), shown once (one row with its name, within the form holding the empty fields the upload is kept in, or
# around the resume's box), and
# the one control in that row (its name, its Download, its Delete; never further up than a row with a file box or a
# form in it) that says it deletes or removes, and nothing else: shown, and only deleting (never a form's submit
# button, a box, or a link to another page; the review of 0.3.153). Marked data-ja-unkept; true when there was one
UNKEPT_DELETE_JS = "(name) => {" + _RESUME_UPLOADS + r"""
  document.querySelectorAll('[data-ja-unkept]').forEach((el) => el.removeAttribute('data-ja-unkept'));
  const mine = uploads.find((u) => u.file === name && u.box.__jaUploaded === name && u.kept.length >= 2
                                   && !u.kept.some(filled));
  if (!mine) return false;
  // (within the form holding those fields, or the resume box's own part of the page: the blocks around it up to
  // one with a form in it. EMD's row with the file's name and Delete is beside its box, above the form, run 64)
  const forms = [...new Set(mine.kept.map((el) => el.form).filter(Boolean))];
  let area = null;
  for (let n = mine.box.parentElement, d = 0; n && n !== document.body && d < 6 && !n.querySelector('form');
       n = n.parentElement, d++) area = n;
  const within = (el) => !forms.length || forms.some((f) => f.contains(el)) || !!area && area.contains(el);
  const shown = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const txt = (el) => (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
  const says = (el) => [el.getAttribute('aria-label') || '', el.getAttribute('title') || '', txt(el)]
    .some((t) => /^(?:delete|remove)(?: file| (?:the )?(?:resume|cv|document))?$/i.test(t.trim()));
  const only = (el) => el.tagName === 'A' ? /^(?:#.*|javascript:.*)?$/i.test((el.getAttribute('href') || '').trim())
    : el.tagName === 'BUTTON' ? !el.form || el.type === 'button' : el.tagName !== 'INPUT';
  const rows = [...document.querySelectorAll('span, div, p, a, li, td')]
    .filter((el) => el.childElementCount === 0 && txt(el) === name && shown(el) && within(el));
  if (rows.length !== 1) return false;  // (the name twice, a cover letter's say: which is the resume's isn't sure)
  // (a row with another file's name in it is a list of files: a Delete there may be the other file's)
  const another = (row) => [...row.querySelectorAll('*')].some((el) => el.childElementCount === 0 && el !== rows[0]
    && /\.[a-z][a-z0-9]{1,4}$/i.test(txt(el)) && txt(el) !== name);
  for (let row = rows[0].parentElement, d = 0; row && d < 3; row = row.parentElement, d++) {
    if (row.matches('form') || row.querySelector('form, input[type="file"]') || txt(row).length > 300
        || another(row)) break;
    const controls = [...row.querySelectorAll('a, button, [role="button"]')].filter((el) => shown(el) && says(el));
    if (controls.length > 1 || controls.length && !only(controls[0])) return false;
    if (controls.length) {
      controls[0].setAttribute('data-ja-unkept', '1');
      return true;
    }
  }
  return false;
}
"""

# After that Delete: whether the page still shows the file's name anywhere (a site that asks first, or takes a
# moment); once it doesn't, the boxes the desk gave it to forget they were (UNKEPT_FORGET_JS), so it goes up again.
# UNKEPT_PRESSED_SHOWN_JS: whether the Delete pressed is still there (the name shown elsewhere too: a note of it)
UNKEPT_SHOWN_JS = "(name) => (document.body.innerText || '').includes(name)"
UNKEPT_PRESSED_SHOWN_JS = """() => {
  const el = document.querySelector('[data-ja-unkept="1"]');
  return !!el && el.isConnected && el.getClientRects().length > 0;
}"""
UNKEPT_FORGET_JS = r"""
(name) => {
  document.querySelectorAll('input[type="file"]').forEach((box) => {
    if (box.__jaUploaded === name) { delete box.__jaUploaded; box.value = ''; }
  });
}
"""

# What a resume (or cover letter) box shows, as Workday lists it: the box's own part of the page (as the form reader
# reads what it shows, uploadedNear: the wrappers around it up to one holding another form control or another file box,
# and the first holding Workday's file items), and in it the items Workday lists each file in (data-automation-id
# "file-upload-item", its name in "file-upload-item-name", "Successfully Uploaded!"). Only Workday's: that's where an
# account's last resume is kept (NXP's, the weekly probe of Oct 2026). Another site's list of stored files may be the
# person's own file library, where a Delete takes the file off their account: never touched (Applier._replace_kept).
# The body of the scripts below, run on the box (`el`)
_KEPT_ITEMS = r"""
  const shown = (x) => x.getClientRects().length > 0 && getComputedStyle(x).visibility !== 'hidden';
  const txt = (x) => (x.innerText || x.textContent || '').replace(/\s+/g, ' ').trim();
  const ITEM = '[data-automation-id="file-upload-item"]';
  const NAME = '[data-automation-id="file-upload-item-name"]';
  const UPLOADED = /\bsuccessfully uploaded\b|\bupload(?:ed)? (?:completed? )?successfully\b|\bfile upload completed\b/i;
  let area = null;
  for (let n = el.parentElement, d = 0; n && n !== document.body && d < 6; n = n.parentElement, d++) {
    if ([...n.querySelectorAll('input, select, textarea')].some((x) => x !== el && x.type !== 'hidden'
        && (x.type === 'file' || x.getClientRects().length > 0))) break;
    area = n;
    if (n.querySelector(ITEM)) break;
  }
  const items = area ? [...area.querySelectorAll(ITEM)].filter(shown) : [];
  // (a file's name: its item's own name, within three levels of it)
  const nameOf = (item) => {
    const names = [...item.querySelectorAll(NAME)].filter((n) => {
      let d = 0;
      for (let p = n.parentElement; p && p !== item; p = p.parentElement) d++;
      return d < 3;
    });
    return names.length === 1 ? txt(names[0]) : names.length ? null : '';
  };
"""

# An upload box showing a file, before the file tailored for this job goes in place of one kept from before
# (Applier._replace_kept): "mine" where the desk sent a file into this box itself (its own upload, never one kept from
# before, whatever its name), "other" where the files it shows aren't in Workday's list (_KEPT_ITEMS: never touched), ""
# otherwise. Never "there" by a name alone: every tailored resume is named <First>_<Last>_Resume.pdf, so a file kept
# from the last application at the same employer has the name of this job's tailored one
KEPT_STATE_JS = "(el) => {" + _KEPT_ITEMS + r"""
  if (el.__jaUploaded) return 'mine';
  return items.length ? '' : 'other';
}
"""

# The Delete (or Remove) of the file a box shows as kept from before, run on the box, for the file tailored for this job
# to go in its place: in Workday's list alone (_KEPT_ITEMS), its own item: the one with the file's name (`name`), or,
# where the box shows no name (''), the box's one item, which says it's uploaded. Only as 0.3.153's Delete is: the item
# its own row (no box, no form and no other file's name in it, at most 300 characters), and in it the one control that
# says it deletes or removes (never one naming another file, "Delete other.pdf"), shown, and only deleting (never a
# form's submit button, a reset, or a link to another page). Never a control outside it: a saved block's Delete, a
# section's Remove, another file's. Marks it data-ja-kept-delete; true when there was one
KEPT_DELETE_JS = "(el, name) => {" + _KEPT_ITEMS + r"""
  document.querySelectorAll('[data-ja-kept-delete]').forEach((x) => x.removeAttribute('data-ja-kept-delete'));
  const said = (x) => [x.getAttribute('aria-label') || '', x.getAttribute('title') || '', txt(x)]
    .map((t) => t.trim()).filter(Boolean);
  const DELETES = /^(?:delete|remove)(?: (?:the )?(?:file|resume|cv|document|cover letter|attachment))?$/i;
  const NAMING = /^(?:delete|remove)(?: file)?:?\s+(.+)$/i;
  const named = (t) => { const m = !DELETES.test(t) && NAMING.exec(t); return m ? m[1].trim() : ''; };
  const deletes = (x) => {
    const words = said(x);
    if (words.some((t) => named(t) && named(t) !== name)) return false;  // (another file's, or another thing's)
    return words.some((t) => DELETES.test(t) || !!name && named(t) === name);
  };
  const only = (x) => x.tagName === 'A' ? /^(?:#.*|javascript:.*)?$/i.test((x.getAttribute('href') || '').trim())
    : x.tagName === 'BUTTON' ? !x.form || x.type === 'button' : x.tagName !== 'INPUT';
  const rows = items.filter((item) => nameOf(item) === name);
  // (no name: the box's one item, saying it's uploaded; a name: the one item with it)
  if (rows.length !== 1 || !name && (items.length !== 1 || !UPLOADED.test(txt(rows[0])))) return false;
  const row = rows[0];
  if (txt(row).length > 300 || row.querySelector('input, select, textarea, form')) return false;
  const found = [...row.querySelectorAll('a, button, [role="button"]')].filter((x) => shown(x) && deletes(x));
  if (found.length !== 1 || !only(found[0])) return false;
  found[0].setAttribute('data-ja-kept-delete', '1');
  return true;
}
"""

# After that Delete, in the box's frame: how many of Workday's file items show that file (its name, or with none, no
# name and "uploaded"). The file is gone once there are fewer than before the press: never by its Delete alone going (a
# page that draws its list again), nor by its name gone from the page (a note may name it)
KEPT_ROWS_JS = r"""(name) => {
  const shown = (x) => x.getClientRects().length > 0 && getComputedStyle(x).visibility !== 'hidden';
  const txt = (x) => (x.innerText || x.textContent || '').replace(/\s+/g, ' ').trim();
  const UPLOADED = /\bsuccessfully uploaded\b|\bupload(?:ed)? (?:completed? )?successfully\b|\bfile upload completed\b/i;
  return [...document.querySelectorAll('[data-automation-id="file-upload-item"]')].filter(shown).filter((item) => {
    const names = [...item.querySelectorAll('[data-automation-id="file-upload-item-name"]')].map(txt);
    return name ? names.includes(name) : !names.some(Boolean) && UPLOADED.test(txt(item));
  }).length;
}"""

# Text boxes the page marks invalid while they show a value: shown, editable, not a menu's
# box, and not the one the person is typing in.
LOST_BOXES_JS = r"""
() => {
  const out = [];
  for (const el of document.querySelectorAll('input[data-ja-id], textarea[data-ja-id]')) {
    const type = (el.getAttribute('type') || 'text').toLowerCase();
    if (!['text', 'email', 'tel', 'url', 'number', 'search'].includes(type) && el.tagName !== 'TEXTAREA') continue;
    if (el.getAttribute('aria-invalid') !== 'true' || el.readOnly || el.disabled) continue;
    if (el.getAttribute('role') === 'combobox' || el.getAttribute('role') === 'spinbutton') continue;
    if (el === document.activeElement || !el.value.trim()) continue;
    if (!el.getClientRects().length || getComputedStyle(el).visibility === 'hidden') continue;
    out.push({ id: el.getAttribute('data-ja-id'), value: el.value });
  }
  return out;
}
"""

# Before opening a dropdown: remember which options are already showing (other menus
# some sites leave open), so they're never mistaken for this field's choices.
MARK_OPTIONS_JS = r"""
() => {
  const visible = (o) => o.getClientRects().length > 0 && getComputedStyle(o).visibility !== 'hidden';
  for (const o of document.querySelectorAll('[role="option"]')) {
    o.removeAttribute('data-ja-before');
    if (visible(o)) o.setAttribute('data-ja-before', (o.innerText || o.textContent || '').replace(/\s+/g, ' ').trim());
  }
}
"""

# The options of *this* field's menu: its aria-controls/aria-owns listbox, else options that
# appeared or changed since MARK_OPTIONS_JS, else (when the field says its menu is open) the
# nearest visible menu. Each is tagged data-ja-opt=<text> so the click hits the right one.
FIELD_OPTIONS_JS = r"""
(el) => {
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const text = (o) => clean(o.innerText || o.textContent);
  const visible = (o) => o.getClientRects().length > 0 && getComputedStyle(o).visibility !== 'hidden';
  const all = Array.from(document.querySelectorAll('[role="option"]')).filter(visible);
  let opts = [];
  for (let n = el, d = 0; n && n.getAttribute && d < 4 && !opts.length; n = n.parentElement, d++) {
    const ref = n.getAttribute('aria-controls') || n.getAttribute('aria-owns');
    const box = ref ? document.getElementById(ref.split(/\s+/)[0]) : null;
    if (box) opts = Array.from(box.querySelectorAll('[role="option"]')).filter(visible);
    // Oracle's lookups (ZIP, City, Address Line 1) list their entries as a grid's cells
    if (box && !opts.length) opts = Array.from(box.querySelectorAll('[role="gridcell"]')).filter(visible);
  }
  if (!opts.length && all.length) {
    // No ARIA link: a field's menu is the one attached to it, opening just below (or above)
    // it and overlapping it horizontally. Menus some sites leave open for earlier fields sit
    // further up the page; options that were already showing before opening rank last.
    const outer = (f) => f.closest('[role="combobox"]') || f;
    const box = (el.closest('[role="combobox"]') || el.parentElement || el).getBoundingClientRect();
    const overlaps = (b, r) => Math.min(b.right, r.right) - Math.max(b.left, r.left) > 0;
    const gapTo = (b, r) => Math.min(Math.abs(b.top - r.bottom), Math.abs(r.top - b.bottom));
    // (drawn over it: more than a joined border's pixel or a rounding)
    const covers = (b, r) => overlaps(b, r) && Math.min(b.bottom, r.bottom) - Math.max(b.top, r.top) > 4;
    // the other dropdowns on the page: a menu that sits nearer one of them is that one's
    // (Micron's previous question kept its menu open over this field and drew it afresh)
    const others = Array.from(document.querySelectorAll('[role="combobox"], [aria-haspopup="listbox"], input[aria-autocomplete]'))
      .map(outer).filter((f) => f !== outer(el) && !f.contains(el) && !el.contains(f) && f.getClientRects().length > 0)
      .map((f) => f.getBoundingClientRect());
    let mine = outer(el).getBoundingClientRect();  // measured like the others, not by its wrapper
    if (!mine.width && !mine.height) mine = box;
    const groups = new Map();
    for (const o of all) {
      const c = o.closest('[role="listbox"]') || o.parentElement;
      groups.set(c, (groups.get(c) || []).concat([o]));
    }
    let best = [], bestGap = Infinity;
    for (const [c, os] of groups) {
      // a menu that was already showing before this field was opened is never its menu
      if (os.every((o) => o.getAttribute('data-ja-before') === text(o))) continue;
      const b = c.getBoundingClientRect();
      if (!overlaps(b, box)) continue;
      const gap = gapTo(b, box);
      // (but never one it's drawn over, while it's clear of this one: Workday's prompt, once a group's own list opens
      // under its header, covers the Country and Prefix lists below it, nearer the Country list's edge than its own
      // box, live probe 47)
      if (others.some((r) => overlaps(b, r) && !(covers(b, r) && !covers(b, mine)) && gapTo(b, r) < gapTo(b, mine))) continue;
      if (gap < 120 && gap < bestGap) { bestGap = gap; best = os; }
    }
    opts = best;
  }
  for (const o of document.querySelectorAll('[data-ja-opt]')) o.removeAttribute('data-ja-opt');
  // (never a list's word that it's empty: Workday's "No Items.", which the desk offered HonorHealth's Skills as a
  // choice, probe 50)
  const empty = /^(?:no (?:items|results|matches|options|data)(?: found| available)?|nothing found)\.?$/i;
  const out = [];
  for (const o of opts) {
    const t = text(o);
    if (t && empty.test(t)) el.setAttribute('data-ja-empty', '1');  // (a list to pick from, that said it's empty)
    if (t && !empty.test(t) && !out.includes(t)) { o.setAttribute('data-ja-opt', t); out.push(t); }
  }
  return out;
}
"""

# Is a CAPTCHA challenge (hCaptcha's or reCAPTCHA's pictures, Cloudflare's check) showing
# in this frame? Their frames sit hidden in many pages until they're needed, and the
# checkbox ones are small: only a big, visible challenge frame counts.
CHALLENGE_JS = r"""
() => Array.from(document.querySelectorAll('iframe')).some((f) => {
  const src = f.getAttribute('src') || '';
  const title = f.getAttribute('title') || '';
  // (and DataDome's frame, its challenge or its block: Wynn's and Boyd's SmartRecruiters postings, live run 144)
  if (!/hcaptcha\.com.*challenge|recaptcha\/(api2|enterprise)\/bframe|challenges\.cloudflare\.com|captcha-delivery\.com/i.test(src)
      && !/(hcaptcha|recaptcha|captcha).*challenge|challenge.*(hcaptcha|recaptcha|captcha)|datadome/i.test(title)) return false;
  const r = f.getBoundingClientRect();
  const s = getComputedStyle(f);
  return r.width > 150 && r.height > 150 && r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth
    && s.visibility !== 'hidden' && s.display !== 'none' && Number(s.opacity || 1) > 0.1;
})
"""


# Is this input one of Workday's search prompts? Those search when Enter is pressed.
WORKDAY_PROMPT_JS = r"""
(el) => el.getAttribute('data-uxi-widget-type') === 'selectinput'
  || !!el.closest('[data-automation-id="multiSelectContainer"], [data-automation-id="multiselectInputContainer"]')
"""


# A jQuery UI multiselect's button ("<id>-button" over a hidden <select multiple>: BrassRing's "Please check each
# applicable box", Edward Jones' run 87), BrassRing's search box standing for one (run 88), or Oracle's cx-multi-select
# (run 144): the choices it has ticked (its select's, and those its widget lists beside it; Oracle's pills), or null for
# any other control
TWIN_TICKED_JS = r"""
(el) => {
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  // what a jQuery UI multiselect has ticked: its hidden select's choices, and those its widget lists under its button
  // ("<id>-button_selection-list"), each read as the choice it names (a widget may keep only its own list: the review)
  const multiTicked = (button, select) => {
    const names = Array.from(select.options).map((o) => clean(o.text)).filter(Boolean);
    const ticked = Array.from(select.selectedOptions).map((o) => clean(o.text)).filter(Boolean);
    const list = document.getElementById(button.id + '_selection-list');
    for (const li of list ? list.querySelectorAll('li') : []) {
      const said = clean(li.textContent);
      const named = names.filter((n) => said === n || said.includes(n)).sort((a, b) => b.length - a.length)[0];
      if (named && !ticked.includes(named)) ticked.push(named);
    }
    return ticked;
  };
  // and BrassRing's search box for several choices (an input naming its select in its "select" attribute): the pills
  // after its box, each read without its Remove button
  const searchTicked = (input, select) => {
    const ticked = Array.from(select.selectedOptions).filter((o) => o.value !== '').map((o) => clean(o.text)).filter(Boolean);
    let list = input.id ? document.getElementById(input.id + '_selection-list') : null;
    for (let s = input.parentElement && input.parentElement.nextElementSibling; s && !list; s = s.nextElementSibling) {
      if (s.classList.contains('selectionList')) list = s;
    }
    for (const li of list ? list.querySelectorAll('li') : []) {
      const copy = li.cloneNode(true);
      copy.querySelectorAll('button, .screenReaderText').forEach((x) => x.remove());
      const said = clean(copy.textContent);
      if (said && !ticked.includes(said)) ticked.push(said);
    }
    return ticked;
  };
  // and Oracle's cx-multi-select: the pills under its box (MSTS' run 144)
  const cx = el.tagName === 'INPUT' ? el.closest('.cx-multi-select-container') : null;
  if (cx && cx.parentElement) {
    return Array.from(cx.parentElement.querySelectorAll(':scope > .cx-multi-select-pill__values '
      + '.cx-multi-select-pill__value-text')).map((p) => clean(p.textContent)).filter(Boolean);
  }
  const stood = el.tagName === 'INPUT' && el.getAttribute('select') ? document.getElementById(el.getAttribute('select')) : null;
  if (stood && stood.tagName === 'SELECT') return stood.multiple ? searchTicked(el, stood) : null;
  const twin = el.id && el.id.endsWith('-button') ? document.getElementById(el.id.slice(0, -'-button'.length)) : null;
  if (!twin || twin.tagName !== 'SELECT' || !twin.multiple) return null;
  return multiTicked(el, twin);
}
"""


# What a Workday search prompt has chosen (its pills), or null for any other field.
WORKDAY_CHOSEN_JS = r"""
(el) => {
  const box = el.closest('[data-automation-id="multiSelectContainer"]')
    || el.closest('[data-automation-id="multiselectInputContainer"]');
  if (!box) return null;
  return Array.from(box.querySelectorAll('[data-automation-id="selectedItem"]'))
    .map((p) => (p.innerText || p.textContent || '').replace(/\s+/g, ' ').trim()).filter(Boolean);
}
"""


# What a dropdown field currently displays: input value, button text, or selected chips.
SHOWN_VALUE_JS = r"""
(el) => {
  // react-select clears its input and shows the choice in a sibling, Workday shows chips:
  // walk up to the nearest wrapper that displays something, ignoring labels and open menus.
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const parts = [];
  if (el.value) parts.push(el.value);
  if (el.tagName !== 'INPUT') parts.push(el.innerText || el.textContent || '');
  for (let n = el.parentElement, d = 0; n && d < 4; n = n.parentElement, d++) {
    const others = Array.from(n.querySelectorAll('input, select, textarea, button')).filter((x) => x !== el && x.type !== 'hidden');
    if (others.length) break;  // that's the surrounding form, not the widget
    const copy = n.cloneNode(true);
    copy.querySelectorAll('label, legend, input, [role="listbox"], [role="option"], [aria-live]').forEach((x) => x.remove());
    const t = clean(copy.textContent);
    if (t && t.length < 120) { parts.push(t); break; }
  }
  return clean(parts.join(' '));
}
"""


# Resolves once nothing has been added to or removed from the page for `quiet` ms
# (or after `most` ms): single-page apps draw the next step after the network is idle.
QUIET_JS = r"""
([quiet, most]) => new Promise((resolve) => {
  let timer;
  const done = () => { observer.disconnect(); clearTimeout(timer); clearTimeout(cap); resolve(true); };
  const observer = new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(done, quiet); });
  const cap = setTimeout(done, most);
  observer.observe(document, { childList: true, subtree: true });
  timer = setTimeout(done, quiet);
})
"""


# A click on the page itself, on no control: closes menus that ignore Escape and focus
# moving away (Eightfold's), the way clicking beside a menu does.
OUTSIDE_CLICK_JS = r"""
() => { for (const t of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'])
  document.body.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, view: window })); }
"""


# Is a dropdown menu open (one with options showing)? Never a list that's part of a dialog over the page unless a
# box names it (aria-controls or aria-owns: an input, a combobox, or a button that opens a list), nor one in a notice
# OPEN_DIALOGS_JS reads: a notice's list of languages, or a cookie center's list of vendors, is no menu to close with
# an Escape (the review of the fix for issue #112, note 41)
OPEN_MENU_JS = r"""
() => {
  /*OPEN_DIALOGS*/
  const OPENS = 'input, [role="combobox"], button[aria-haspopup], [role="button"][aria-haspopup]';
  // (the dialog itself only by an input or a combobox whose pop-up it is: a cookie center's own button names it too)
  const named = (n, d) => !!n.id && [...document.querySelectorAll(
    `[aria-controls~="${CSS.escape(n.id)}"], [aria-owns~="${CSS.escape(n.id)}"]`)]
    .some((b) => !n.contains(b) && b.matches(n === d ? 'input, [role="combobox"]' : OPENS));
  let notices = null;
  const owned = (m) => {
    const d = m.closest('[aria-modal="true"], [role="dialog"], [role="alertdialog"], dialog');
    if (!d) return true;
    if (notices === null) notices = openDialogs().map((o) => o.el);
    if (notices.some((o) => o.contains(m))) return false;
    for (let n = m; n && n !== d.parentElement; n = n.parentElement) if (named(n, d)) return true;
    return false;
  };
  return [...document.querySelectorAll('[role="listbox"], [role="menu"], [role="grid"]')].some((m) =>
    m.tagName !== 'SELECT' && m.getClientRects().length > 0 && getComputedStyle(m).visibility !== 'hidden'
    && (m.getAttribute('role') === 'grid'
      // a grid is a menu only as a field's list (Oracle's lookups), not as a table on the page
      ? !!(m.id && document.querySelector(`[aria-controls~="${CSS.escape(m.id)}"]`)) && !!m.querySelector('[role="gridcell"]')
      : !!m.querySelector('[role="option"], [role="menuitem"]'))
    && owned(m));
}
""".replace("/*OPEN_DIALOGS*/", OPEN_DIALOGS_JS)


# A box's own pop-up drawn as a dialog over the page, the kind OPEN_DIALOGS_JS leaves out of the notices: shown, its
# calendar's days or its list's choices on show, no boxes or switches of its own, no cookie center's, and opened by a
# box outside it (one that names it or something in it, aria-controls or aria-owns; or one that says it has opened a
# dialog or a grid, aria-expanded with aria-haspopup; or, given its id, the box being filled, where its pop-up is a
# dialog or a grid: a combobox's list is no picker, the review's). Eightfold's date picker opens its
# calendar as one, modal: it keeps the focus and swallows the next box's click and keys (issue #112, note 41). None
# while a notice (or a cookie banner) is open over the page: that's answered, never closed here (the review's: a
# notice holding a hidden list of languages was closed by an Escape). How many are open; and first, with `mode`
# "blur", the focus taken off whatever has it; "inside", the focus moved into the last one, unless it's in one
# already; "opener", the focus put on the box that opened it
OPEN_PICKERS_JS = r"""
(arg) => {
  /*OPEN_DIALOGS*/
  const [mode, id] = Array.isArray(arg) ? arg : [arg, ''];
  const shown = (n) => n.getClientRects().length > 0 && getComputedStyle(n).visibility !== 'hidden';
  const BOX = 'input:not([type="hidden"]), select, textarea, [role="switch"], [role="checkbox"], [role="radio"], '
    + '[role="textbox"], [role="combobox"]';
  const COOKIE = /cookie|onetrust|cybot|truste|gdpr|consent|privacy/i;
  const drawn = [...document.querySelectorAll('[role="dialog"], [aria-modal="true"], dialog[open]')].filter((d) => shown(d)
    && [...d.querySelectorAll('[role="grid"] [role="gridcell"], [role="listbox"] [role="option"]')].some(shown)
    && ![...d.querySelectorAll(BOX)].some(shown)
    && !COOKIE.test(`${d.id} ${typeof d.className === 'string' ? d.className : ''} ${d.getAttribute('aria-label') || ''}`));
  if (!drawn.length || openDialogs().length) return 0;
  const own = id ? document.querySelector(`[data-ja-id="${CSS.escape(id)}"]`) : null;
  // (a pop-up that's a dialog or a grid: a combobox's list is a menu, _close_menus')
  const pops = (b) => /^(dialog|grid)$/.test(b.getAttribute('aria-haspopup') || '');
  const opens = (b, d) => {
    if (!b || d.contains(b) || !shown(b)) return false;
    const refs = `${b.getAttribute('aria-controls') || ''} ${b.getAttribute('aria-owns') || ''}`.split(/\s+/).filter(Boolean);
    if (refs.some((r) => { const t = document.getElementById(r); return !!t && (t === d || d.contains(t)); })) return true;
    return pops(b) && (b.getAttribute('aria-expanded') === 'true' || b === own);
  };
  const boxes = [...document.querySelectorAll('input, button, [role="combobox"]')];
  const openerOf = (d) => (opens(own, d) ? own : boxes.find((b) => opens(b, d)));
  const tied = drawn.filter((d) => !!openerOf(d));
  const open = tied.filter((d) => !tied.some((o) => o !== d && o.contains(d)));
  if (!open.length) return 0;
  const a = document.activeElement, d = open[open.length - 1];
  if (mode === 'blur' && a && a !== document.body) a.blur();
  if (mode === 'inside' && !(a && open.some((o) => o.contains(a)))) {
    const target = d.querySelector('[tabindex="0"], [aria-selected="true"] [tabindex], button:not([disabled])') || d;
    if (target === d && !d.hasAttribute('tabindex')) d.setAttribute('tabindex', '-1');
    target.focus();
  }
  if (mode === 'opener') openerOf(d).focus();
  return open.length;
}
""".replace("/*OPEN_DIALOGS*/", OPEN_DIALOGS_JS)


# A date picker's calendar, for the day `iso` ("2026-11-02"): the dialog or grid its box names (aria-controls), else
# the last calendar shown in a dialog that wasn't before the box was pressed (`mark`: the dialogs shown now marked as
# before, data-ja-cal-before, and nothing else done). Its days are read from their title or data attribute (rc-picker's,
# as Eightfold's has them: "2026-11-02") or from their words ("Monday 2 November 2026", "November 2, 2026"). The day
# shown is marked data-ja-day (its button, where it has one) and "day" returned; else, past the days shown, the
# calendar's next month's button (one its words say moves a month, never a form's "Next") is marked data-ja-day-nav and
# "next" returned ("back" for the month before); "none" without a calendar, "unread" with no day it can read,
# "stuck" with no button to move on, or only one that's disabled (the calendar's last month).
DAY_CELL_JS = r"""
([id, iso, mark]) => {
  for (const n of document.querySelectorAll('[data-ja-day], [data-ja-day-nav]')) {
    n.removeAttribute('data-ja-day'); n.removeAttribute('data-ja-day-nav');
  }
  const shown = (n) => n.getClientRects().length > 0 && getComputedStyle(n).visibility !== 'hidden';
  const DIALOGS = '[role="dialog"], [aria-modal="true"], dialog[open]';
  if (mark) {
    for (const d of document.querySelectorAll(DIALOGS)) d.toggleAttribute('data-ja-cal-before', shown(d));
    return '';
  }
  const box = document.querySelector(`[data-ja-id="${CSS.escape(id)}"]`);
  const ref = box && (box.getAttribute('aria-controls') || box.getAttribute('aria-owns'));
  let cal = ref ? document.getElementById(ref.split(/\s+/)[0]) : null;
  if (!cal || !shown(cal) || !cal.querySelector('[role="grid"], table')) {
    cal = [...document.querySelectorAll(DIALOGS)]
      .filter((d) => shown(d) && !d.hasAttribute('data-ja-cal-before') && d.querySelector('[role="grid"], table')).pop() || null;
  }
  // (react-datepicker's, beside its box: no dialog, its days not table cells)
  /*PHENOM*/
  if (!cal && PHENOM) cal = [...document.querySelectorAll('.react-datepicker')].filter(shown).pop() || null;
  const DAYS = '[role="gridcell"], td' + (PHENOM ? ', .react-datepicker__day' : '');
  if (!cal) return 'none';
  const MONTHS = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'];
  const fromWords = (words) => {
    const w = (words || '').toLowerCase();
    const month = MONTHS.findIndex((m) => new RegExp(`\\b${m}[a-z]*\\b`).test(w));
    const year = /\b(\d{4})\b/.exec(w);
    const day = /(?:^|[^\d])(\d{1,2})(?![\d])/.exec(w.replace(/\b\d{4}\b/g, ' '));
    return month >= 0 && year && day ? `${year[1]}-${String(month + 1).padStart(2, '0')}-${day[1].padStart(2, '0')}` : '';
  };
  const dayOf = (c) => {
    for (const v of ['title', 'data-date', 'data-value', 'data-day', 'datetime']) {
      const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(c.getAttribute(v) || '');
      if (m) return m[0];
    }
    const named = [c, ...c.querySelectorAll('[aria-label], [title]')].map((n) => n.getAttribute('aria-label') || '');
    return named.map(fromWords).find(Boolean) || '';
  };
  const cells = [...cal.querySelectorAll(DAYS)].filter(shown);
  const days = cells.map((c) => [c, dayOf(c)]).filter(([, d]) => d);
  if (!days.length) return 'unread';
  const off = (c) => c.getAttribute('aria-disabled') === 'true' || /\bdisabled\b/i.test(c.className || '')
    || !!c.querySelector('[aria-disabled="true"], [disabled]');
  const hit = days.find(([c, d]) => d === iso && !off(c));
  if (hit) {
    const [c] = hit;
    (c.querySelector('[role="button"], button') || c).setAttribute('data-ja-day', iso);
    return 'day';
  }
  const later = days.every(([, d]) => d < iso), earlier = days.every(([, d]) => d > iso);
  if (!later && !earlier) return 'stuck';  // (the day shown, but not to be picked: one the calendar keeps out)
  const words = (b) => `${b.getAttribute('aria-label') || ''} ${b.getAttribute('title') || ''} ${b.getAttribute('data-testid') || ''} `
    + (typeof b.className === 'string' ? b.className.replace(/[-_]/g, ' ') : '');
  const buttons = [...cal.querySelectorAll('button, [role="button"]')].filter((b) => shown(b) && !b.closest(DAYS));
  const way = later ? /\bnext\b/i : /\bprev(ious)?\b/i;
  const nav = buttons.find((b) => way.test(words(b)) && /\bmonth\b/i.test(words(b)));
  if (!nav || nav.disabled || nav.getAttribute('aria-disabled') === 'true') return 'stuck';
  nav.setAttribute('data-ja-day-nav', '1');
  return (later ? 'next' : 'back') + (PHENOM ? ` ${days[0][1]}` : '');  // (with what it shows: a press is waited for)
}
""".replace("/*PHENOM*/", PHENOM_JS)


# A calendar of months (PrimeVue's month box, Michaels'; react-datepicker's month view): the one its box names
# (aria-controls), else the react-datepicker on show, else the last dialog opened since the box was pressed. Its year is
# moved to by its own "Previous Year" and "Next Year" (marked data-ja-day-nav, "back" or "next" returned) and the month
# then marked data-ja-day ("month"). "none" without a calendar, "days" for one of days (not twelve months), "stuck"
# where it has no year to read, no button to move, or the month may not be picked. "Today" and "Clear" are never read
MONTH_CELL_JS = r"""
([id, year, month]) => {
  for (const n of document.querySelectorAll('[data-ja-day], [data-ja-day-nav]')) {
    n.removeAttribute('data-ja-day'); n.removeAttribute('data-ja-day-nav');
  }
  const shown = (n) => n.getClientRects().length > 0 && getComputedStyle(n).visibility !== 'hidden';
  const box = document.querySelector(`[data-ja-id="${CSS.escape(id)}"]`);
  const ref = box && (box.getAttribute('aria-controls') || box.getAttribute('aria-owns'));
  let cal = ref ? document.getElementById(ref.split(/\s+/)[0]) : null;
  if (!cal || !shown(cal)) cal = [...document.querySelectorAll('.react-datepicker')].filter(shown).pop() || null;
  if (!cal) {
    cal = [...document.querySelectorAll('[role="dialog"], [aria-modal="true"], dialog[open]')]
      .filter((d) => shown(d) && !d.hasAttribute('data-ja-cal-before')).pop() || null;
  }
  if (!cal) return 'none';
  const MONTHS = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'];
  const said = (n) => (n.textContent || '').trim().toLowerCase().replace(/\.$/, '');
  const full = ['january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september', 'october',
                'november', 'december'];
  const cells = new Map();
  for (const n of cal.querySelectorAll('td, [role="gridcell"], [role="option"], span, div, button')) {
    if (n.children.length || !shown(n)) continue;
    const at = MONTHS.indexOf(said(n)) >= 0 ? MONTHS.indexOf(said(n)) : full.indexOf(said(n));
    if (at >= 0 && !cells.has(at)) cells.set(at, n);
  }
  if (cells.size < 12) return 'days';
  const months = new Set(cells.values());
  const title = [...cal.querySelectorAll('button, div, span, h2, h3')]
    .find((n) => shown(n) && !months.has(n) && /^(19|20)\d\d$/.test((n.textContent || '').trim()));
  if (!title) return 'stuck';
  const now = Number(title.textContent.trim());
  if (now !== year) {
    const words = (b) => `${b.getAttribute('aria-label') || ''} ${b.getAttribute('title') || ''} `
      + (typeof b.className === 'string' ? b.className.replace(/[-_]/g, ' ') : '');
    const way = now < year ? /\bnext\b/i : /\bprev(ious)?\b/i;
    const nav = [...cal.querySelectorAll('button, [role="button"]')]
      .find((b) => shown(b) && !months.has(b) && way.test(words(b)) && /\byear\b/i.test(words(b)));
    if (!nav || nav.disabled || nav.getAttribute('aria-disabled') === 'true') return 'stuck';
    nav.setAttribute('data-ja-day-nav', '1');
    return `${now < year ? 'next' : 'back'} ${now}`;
  }
  const cell = cells.get(month - 1);
  if (cell.getAttribute('aria-disabled') === 'true' || /\bdisabled\b/i.test(cell.className || '')) return 'stuck';
  cell.setAttribute('data-ja-day', `${year}-${month}`);
  return 'month';
}
"""

# What a calendar's text box says about how it takes a date: its own words (placeholder, hint, label), and what the
# other calendar boxes on the page hold
DATE_WORDS_JS = r"""
(el) => {
  const text = (ids) => (ids || '').split(/\s+/).filter(Boolean)
    .map((i) => (el.ownerDocument.getElementById(i) || {}).textContent || '').join(' ');
  const words = [el.getAttribute('placeholder'), el.getAttribute('aria-label'), el.getAttribute('title'),
                 text(el.getAttribute('aria-describedby')), ...Array.from(el.labels || [], (l) => l.textContent)];
  const others = [...el.ownerDocument.querySelectorAll(
    '.react-datepicker__input-container input, .react-datepicker-wrapper input')]
    .filter((o) => o !== el && o.value).map((o) => o.value.trim());
  return {words: words.filter(Boolean).join(' '), others};
}
"""

# A tab looked in on (BrowserSession.peek, every few seconds while a job waits on the person): a frame's form (not a
# CAPTCHA's own frame's), its words and any CAPTCHA in it, in one call, not three (the review of Oct 15)
# The form reader's ids on a page's boxes and groups of ticks, in the order they stand (browser.box_order), and each
# frame's `lang` (after \x03)
BOX_ORDER_JS = """() => {
  const ids = [], lang = document.documentElement.getAttribute('lang');
  if (lang) ids.push('\\u0003' + lang);
  const walk = (root) => {
    for (const el of root.querySelectorAll('*')) {
      for (const one of [el.getAttribute('data-ja-id'), el.getAttribute('data-ja-gid-member')].filter(Boolean))
        ids.push(one);
      // (editable text the reader gave no id: its name and whether it holds words, never the words)
      if (!el.getAttribute('data-ja-id') && el.isContentEditable && !el.parentElement?.isContentEditable
          && el.getClientRects().length) {
        const by = document.getElementById(el.getAttribute('aria-labelledby') || '');
        const name = (el.getAttribute('aria-label') || by?.textContent || '').trim().slice(0, 200);
        if (name) ids.push('\\u0001' + JSON.stringify([name, !!el.textContent.trim()]));
      }
      if (el.shadowRoot) walk(el.shadowRoot);
    }
  };
  walk(document);
  return ids;
}"""

PEEK_JS = ("([form, prefix]) => ({found: form ? (" + EXTRACT_JS.strip() + ")(prefix) : {}, text: ("
           + VISIBLE_TEXT_JS.strip() + ")(), challenge: !!(" + CHALLENGE_JS.strip() + ")()})")


# The person's own change to a box at a stop (pipeline.Applier.corrections). TOUCH_MARK_JS runs in an isolated world of
# a form frame of the desk's own making (Browser.mark_touches: a world the page's scripts can't reach, with its own
# globals and prototypes: a page that patched addEventListener or set window's properties touches none of it). There,
# in the capture phase on window, it hears the browser's own trusted key and press events (keydown, pointerdown,
# mousedown, touchstart: event.isTrusted, which no page script can make) and keeps the last one's target, fixed when it
# was sent (never the focused element, which a page's script can move). A box's `input` counts only when that last act,
# within ACT_MS, was aimed at the box itself, a part of it or its label; the act is then used up. Any other input on a
# box (a page's script typing with execCommand, an event it made, or a later rewrite) drops the box again, and a box
# whose value changed after its counted input (a script that sets it silently) is not given either: what is offered is
# only what the person's own act left there. A page's own capture listener on window, added first, runs before this
# one; it can't change a sent event's target, so it can't move the person's act to another box. Playwright's own key
# presses and clicks are trusted too, so the mark is set only after the desk's last act at the stop, and the desk's or
# Claude's tools acting in the tab since is told apart by Browser.acts. It keeps the elements and a short hash of each
# counted value alone (never a value; nothing on the element nor on the page's window).
# A file the person puts in (chosen in a file box, dropped or pasted: trusted events) is kept by its name alone, with the
# heading of the button whose menu took it (a resume's, formjs's listedFiles): the file box that menu brought up, or,
# where it brought up none, the last button pressed; else the file box's own label ("Transcript"). null where none of
# these is known: a file dropped or pasted, or chosen in a box with no label.
# Known: a site's script that types into the very box the person just pressed, within the second, is still heard as
# theirs; the offer shows the value and is kept only on their Yes.
# TOUCHED_JS, in the same world, gives the ids (data-ja-id, a group's data-ja-gid-member) of the boxes changed so
TOUCH_MARK_JS = """(() => {
  const ACT_MS = 1000;
  const touched = new Map();  // (box -> a hash of what the person's act left in it)
  let last = null;  // (the last trusted key or press: its target as sent, and when)
  let acted = false;  // (whether there was one at all, anywhere on the page)
  let cards = false;  // (whether one was in a saved job card or its editor: UKG Pro's, browser_blocks)
  const ticked = new Set();  // (tick boxes pressed: the box or its label, never a link or button in the label)
  const filed = [];  // (the files chosen, dropped or pasted: their names, and the heading of the menu that took them)
  let opener = null;  // (the button that opens a menu, where it was the last pressed, with the file boxes shown before)
  const from = new Map();  // (a file box a menu brought up -> the heading of that menu's button)
  const words = (el) => (el ? (el.innerText || el.textContent || '') : '').replace(/\\s+/g, ' ').trim();
  const said = (box) => {
    const v = (box.type === 'radio' || box.type === 'checkbox') ? String(!!box.checked) : String(box.value || '');
    let h = 2166136261;
    for (let i = 0; i < v.length; i++) { h ^= v.charCodeAt(i); h = Math.imul(h, 16777619); }
    return (h >>> 0) + ':' + v.length;
  };
  const shownFiles = () => Array.from(document.querySelectorAll('input[type="file"]'))
    .filter((i) => i.getClientRects().length > 0);
  const press = (t) => {
    const over = opener && t.closest('[role="dialog"], [role="alertdialog"], [role="menu"], dialog');
    if (over && !over.contains(opener.el)) return;  // (in the menu it opened)
    const el = t.closest('[aria-haspopup]');
    if (!el) {
      opener = null;
      return;
    }
    const by = el.getAttribute('aria-labelledby');
    const heading = by ? by.split(/\\s+/).filter((i) => i && i !== el.id)
      .map((i) => words(document.getElementById(i))).join(' ').trim() : words(el);
    opener = {el, heading, before: shownFiles(), brought: false};
  };
  const names = (files) => Array.from(files || []).map((f) => String(f.name));
  const named = (box) => (box.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean)
    .map((i) => words(document.getElementById(i))).join(' ').trim() || box.getAttribute('aria-label')
    || Array.from(box.labels || []).map(words).join(' ').trim() || null;
  const aim = (e) => {
    try {
      if (e instanceof Event && e.isTrusted && e.target instanceof Element) {
        last = {el: e.target, at: performance.now()};
        acted = true;
        cards = cards || !!e.target.closest(
          'li[data-automation="panel-list-item"], [data-automation="work-experience-item"]');
        if (e.type !== 'keydown' || e.key === 'Enter' || e.key === ' ') press(e.target);
        const on = e.type !== 'keydown' || e.key === ' ';
        const box = on && !e.target.closest('a, button, [role=link], [role=button]')
          && (e.target.closest('label')?.control || e.target);
        if (box && box.matches('input[type=checkbox], [role=checkbox]')) ticked.add(box);
      }
    } catch (_) {}
  };
  for (const kind of ['keydown', 'pointerdown', 'mousedown', 'touchstart']) window.addEventListener(kind, aim, true);
  const meant = (box, el) => {
    if (el === box || box.contains(el)) return true;
    const label = el.closest('label');
    return !!label && (label.control === box || label.contains(box));
  };
  window.addEventListener('input', (e) => {
    try {
      const box = e.target;
      if (!(box instanceof Element)) return;
      if (e instanceof Event && e.isTrusted && last && performance.now() - last.at <= ACT_MS && meant(box, last.el)) {
        touched.set(box, said(box));
        last = null;
      } else {
        touched.delete(box);
      }
    } catch (_) {}
  }, true);
  window.addEventListener('click', () => {
    const o = opener;
    if (o) setTimeout(() => {
      for (const i of shownFiles().filter((i) => !o.before.includes(i))) {
        o.brought = true;
        from.set(i, o.heading);
      }
    }, 0);
  }, true);
  window.addEventListener('change', (e) => {
    const box = e.target;
    if (!e.isTrusted || !(box instanceof HTMLInputElement) || box.type !== 'file' || !box.files.length) return;
    filed.push({heading: from.get(box) || (opener && !opener.brought ? opener.heading : named(box)),
                names: names(box.files)});
  }, true);
  for (const [kind, from] of [['drop', 'dataTransfer'], ['paste', 'clipboardData']]) {
    window.addEventListener(kind, (e) => {
      if (!e.isTrusted || !e[from] || !e[from].files.length) return;
      opener = null;  // (a drop on a file box is a change of it too)
      filed.push({heading: null, names: names(e[from].files)});
    }, true);
  }
  globalThis.__jaFiled = () => filed;
  globalThis.__jaTicked = () => Array.from(ticked).map((el) => el.getAttribute('data-ja-id') || '').filter(Boolean);
  globalThis.__jaActed = () => acted;
  globalThis.__jaCards = () => cards;
  globalThis.__jaRead = () => Array.from(touched).map(([el, h]) => {
    if (!el.isConnected || said(el) !== h) return '';
    const g = el.closest('[data-ja-gid-member]');
    if (g) return g.getAttribute('data-ja-gid-member') || '';
    const t = el.closest('[data-ja-id]');
    return t ? (t.getAttribute('data-ja-id') || '') : '';
  }).filter(Boolean);
  return true;
})()"""
ACTED_JS = "(typeof globalThis.__jaActed === 'function' ? globalThis.__jaActed() : null)"
CARDS_TOUCHED_JS = "(typeof globalThis.__jaCards === 'function' ? globalThis.__jaCards() : null)"
FILED_JS = "(typeof globalThis.__jaFiled === 'function' ? globalThis.__jaFiled() : null)"
TICKED_JS = "(typeof globalThis.__jaTicked === 'function' ? globalThis.__jaTicked() : null)"
TOUCHED_JS = "(typeof globalThis.__jaRead === 'function' ? globalThis.__jaRead() : null)"
