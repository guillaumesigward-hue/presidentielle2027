// Run the actual page script against the committed data and a minimal DOM.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const path = require('node:path');
const html = fs.readFileSync('index.html', 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
assert(html.includes('Comparer les politiques qui concernent votre foyer'));
assert(html.includes('Santé, ALD, accès aux soins et protection sociale'));
assert(html.includes('Aucun renseignement sur votre foyer n’est demandé, transmis ou enregistré.'));
assert(html.includes('sans pouvoir garantir une couverture exhaustive à 100 %'));
const elements = {};
const buttons = ['ecole', 'sante', 'energie', 'fiscalite', 'ecologie'].map(theme => ({
  dataset: { theme }, classList: { add() {}, remove() {} },
  setAttribute() {}, addEventListener(event, callback) { this.click = callback; }
}));
const requests = [];
const context = vm.createContext({
  console, Date, document: {
    getElementById(id) { return elements[id] ||= { innerHTML: '' }; },
    querySelectorAll() { return buttons; }
  }, fetch: async url => {
    requests.push(url);
    const chemin = url.split('?')[0];
    if (chemin === 'data/suivi.json') {
      return { ok: true, json: async () => ({
        last_checked_utc: new Date().toISOString(), last_checked_fr: '10 octobre 2026',
        sources: { blast: { ok: true, etat_extraction: 'partielle', extractions_vides: 6 },
          disclose: { ok: false } }
      }) };
    }
    return { ok: true, json: async () => JSON.parse(fs.readFileSync(path.join(process.env.SITE_DATA_DIR || '.', chemin), 'utf8')) };
  }
});
vm.runInContext(script, context);
setImmediate(() => {
  assert.equal(requests.length, 3);
  assert(!requests.some(url => url.includes('a_valider')));
  for (const id of ['candidatures-grid', 'sondages-grid', 'programmes-grid', 'decision-grid', 'actualites-grid', 'sources-grid']) {
    assert(elements[id].innerHTML.includes('<article'), id);
    assert(!elements[id].innerHTML.includes('undefined'), id);
  }
  assert(elements['actualites-grid'].innerHTML.includes('David Lisnard dans LEGEND'));
  assert(elements['actualites-grid'].innerHTML.includes('source non indépendante'));
  assert(elements['actualites-candidat'].innerHTML.includes('David Lisnard'));
  assert(elements.dates.innerHTML.includes('Dernière vérification éditoriale des fiches'));
  for (const button of buttons) {
    button.click();
    assert(elements['programmes-grid'].innerHTML.includes('<article'));
  }
  const programmes = JSON.parse(fs.readFileSync(path.join(process.env.SITE_DATA_DIR || '.', 'data/programmes.json'), 'utf8'));
  const lisnard = programmes.pretendants.find(personne => personne.nom === 'David Lisnard');
  assert(lisnard.axes_generaux.dernier_controle_sources);
  assert(elements['programme-lisnard-axes'].innerHTML.includes('Vue d’ensemble et autres volets du programme officiel'));
  assert(elements['programme-lisnard-axes'].innerHTML.includes('Sécurité et justice'));
  assert(elements['programme-lisnard-axes'].innerHTML.includes('Immigration'));
  assert(elements['programme-lisnard-axes'].innerHTML.includes('Agriculture et souveraineté alimentaire'));
  assert(elements['programme-lisnard-axes'].innerHTML.includes(`Sources contrôlées le ${lisnard.axes_generaux.dernier_controle_sources}`));
  vm.runInContext("themeActif = 'ecole'; afficherProgrammes()", context);
  assert(elements['programmes-grid'].innerHTML.includes('programme officiel de Nouvelle Énergie'));
  const datesControleEcole = programmes.pretendants
    .map(personne => personne.themes?.ecole?.dernier_controle_sources)
    .filter(Boolean);
  assert(datesControleEcole.some(date => elements['programmes-grid'].innerHTML.includes(`Sources de cette fiche contrôlées le ${date}.`)));
  assert(elements['decision-grid'].innerHTML.includes('Mesures documentées'));
  assert(elements['decision-grid'].innerHTML.includes('Effets et limites documentés'));
  assert(!elements['decision-grid'].innerHTML.includes('score-candidat'));
  elements['decision-axe'].value = 'patrimoine';
  vm.runInContext('afficherAideDecision()', context);
  assert(elements['decision-grid'].innerHTML.includes('Éléments documentés'));
  assert(elements['decision-grid'].innerHTML.includes('Financement'));
  assert.equal(vm.runInContext('lienSource("javascript:alert(1)", "x")', context), '');
  const resume = vm.runInContext('afficherResume({controle:"automatique",resume_statut:"disponible",resume:"<script>alert(1)</script>",source:"Test",resume_limite:"Texte accessible"})', context);
  assert(resume.includes('&lt;script&gt;'));
  assert(!resume.includes('<script>'));
  assert(vm.runInContext('afficherResume({controle:"automatique",resume_statut:"indisponible"})', context).includes('indisponible'));
  const point = vm.runInContext(`afficherPointReflexion({point_reflexion:{version:"lecture-thematique-v2",analyse_par_sujet:[{theme:"École",statut:"aborde",elements:["École <publique>"]},{theme:"Santé",statut:"non_aborde",elements:[]}]}})`, context);
  assert(point.includes('Sujets et éléments correspondants'));
  assert(point.includes('Sujet non abordé.'));
  assert(point.includes('&lt;publique&gt;'));
  assert(!point.includes('Information relevée'));
  assert(!point.includes('À vérifier'));
  assert(!point.includes('Avis de lecture'));
  assert(vm.runInContext('escapeHtml("<script>")', context).includes('&lt;'));
  assert(vm.runInContext('afficherSolidite({solidite_documentaire:"bad"})', context).includes('Non évaluée'));
  assert(elements.suivi.innerHTML.includes('extraction partielle'));
  assert(elements.suivi.innerHTML.includes('Source indisponible'));
  vm.runInContext('electionData.actualites = [{titre:"Lien sans texte",date_publication:"2026-11-01",controle:"automatique",resume_statut:"indisponible"},{titre:"Enquête résumée",date_publication:"2026-11-16",controle:"automatique",resume_statut:"disponible",resume:"Résumé attribué",source:"Disclose"}]; afficherActualites()', context);
  assert(elements['actualites-grid'].innerHTML.indexOf('Enquête résumée') < elements['actualites-grid'].innerHTML.indexOf('Lien sans texte'));
  vm.runInContext(`electionData.syntheses_campagne = [
    {candidat:"Jean-Luc Mélenchon",titre:"Bourget",date_evenement:"2026-11-07",paragraphes:[{titre:"Mesures",texte:"<iframe src='x'>"}],url:"https://melenchon.fr/texte",point_reflexion:{version:"lecture-thematique-v2",analyse_par_sujet:[{theme:"École",statut:"aborde",elements:["École publique"]},{theme:"Santé",statut:"non_aborde",elements:[]}]}},
    {candidat:"Édouard Philippe",titre:"Retraites",date_evenement:"2026-11-12",paragraphes:[],url:"https://www.edouardphilippe.fr/programme/retraites"}];
    afficherActualites()`,context);
  assert(elements['syntheses-grid'].innerHTML.includes('Bourget'));
  assert(elements['syntheses-grid'].innerHTML.includes('&lt;iframe'));
  assert(!elements['syntheses-grid'].innerHTML.includes('<iframe'));
  assert(elements['syntheses-grid'].innerHTML.includes('Sujets et éléments correspondants'));
  assert(elements['syntheses-grid'].innerHTML.includes('École publique'));
  elements['actualites-candidat'].value = 'Jean-Luc Mélenchon';
  vm.runInContext('afficherActualites()',context);
  assert(elements['syntheses-grid'].innerHTML.includes('Bourget'));
  assert(!elements['syntheses-grid'].innerHTML.includes('Retraites'));
  elements['actualites-candidat'].value = '';
  vm.runInContext(`electionData.eclairages_automatiques = [{source:"Disclose",titre:"Gouvernement et pollution",url:"https://disclose.ngo/fr/article/test",date_publication:"2026-06-18",themes:["Écologie"],candidats_mentions:[]}];
    electionData.notices_automatiques = [{titre:"Notice officielle",url:"https://www.commission-des-sondages.fr/medias/fichiers/add/1",date_detection:"10 octobre 2026"}];
    themeActif = "ecologie"; afficherProgrammes(); afficherSondages();`, context);
  assert(elements['programmes-grid'].innerHTML.includes('Disclose'));
  assert(elements['notices-automatiques'].innerHTML.includes('Notice officielle'));
  vm.runInContext('suiviData = null; afficherSuivi()', context);
  assert(elements.suivi.innerHTML.includes('restent consultables'));
  vm.runInContext('suiviData = {last_checked_utc:"2000-01-01",sources:{}}; afficherSuivi()', context);
  assert(elements.suivi.innerHTML.includes('dernier contrôle est ancien'));
  console.log('Interface : sections, cinq thèmes, publication et liens vérifiés.');
});
