"""Suivi des supports primaires : texte seulement, aucune vidéo embarquée."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html import unescape
import hashlib
import os
import re
import time
from automatisation import Metadonnees, donnees_article
from delais import delai_reel, DelaiDepasse
from officiel_auto import CAMPAGNES, TextePrincipal, lien_officiel
from pertinence import normaliser, mentions
from resumes_auto import moteur, raison_rejet, extrait_pertinent

VERSION = 'synthese-campagne-v1'
SUPPORTS = [
    ('Jean-Luc Mélenchon', 'https://melenchon.fr/2026/11/07/grand-meeting-du-bourget-notre-programme-de-gouvernement/'),
    ('Édouard Philippe', 'https://www.edouardphilippe.fr/programme/retraites'),
    ('Bruno Retailleau', 'https://www.avecretailleau.fr/projet/theme/logement'),
    ('David Lisnard', 'https://www.unenouvelleenergie.fr/notre-programme/education/'),
    ('David Lisnard', 'https://www.unenouvelleenergie.fr/notre-programme/sante/'),
    ('David Lisnard', 'https://www.unenouvelleenergie.fr/face-a-france-industrie-david-lisnard-presente-ses-propositions-pour-refaire-de-la-france-une-grande-puissance-industrielle/'),
]
SOURCES_RADIO_TV = [
    {'nom': 'Franceinfo', 'url': 'https://www.franceinfo.fr/politique/', 'type': 'radio/television'},
    {'nom': 'France Inter', 'url': 'https://www.radiofrance.fr/franceinter', 'type': 'radio'},
    {'nom': 'RTL', 'url': 'https://www.rtl.fr/actu/politique', 'type': 'radio'},
    {'nom': 'Europe 1', 'url': 'https://www.europe1.fr/politique', 'type': 'radio'},
    {'nom': 'RMC', 'url': 'https://rmc.bfmtv.com/actualites/politique/', 'type': 'radio'},
    {'nom': 'Sud Radio', 'url': 'https://www.sudradio.fr/politique', 'type': 'radio'},
    {'nom': 'TF1 Info', 'url': 'https://www.tf1info.fr/politique/', 'type': 'television'},
    {'nom': 'BFMTV', 'url': 'https://www.bfmtv.com/politique/', 'type': 'television'},
    {'nom': 'Public Sénat', 'url': 'https://www.publicsenat.fr/actualites/politique', 'type': 'television'},
    {'nom': 'LCP', 'url': 'https://lcp.fr/actualites', 'type': 'television'},
]
MAX_LIENS_PAR_SOURCE_MEDIA = 4
MAX_DOCUMENTS = 72


def type_intervention(titre, url):
    texte = normaliser(f'{titre} {url}')
    if re.search(r'\b(meeting|discours|intervention|rassemblement|convention)\b', texte):
        return 'meeting'
    if re.search(r'\b(interviews?|entretiens?|invite(?:e|es|s)?|grand jury|matinale|face a|questions? a)\b', texte):
        return 'interview'
    return None


def lien_media(url, source):
    from urllib.parse import urljoin, urlsplit
    cible = urljoin(source['url'], url)
    parsed = urlsplit(cible)
    origine = urlsplit(source['url'])
    if (parsed.scheme != 'https' or parsed.username or parsed.password
            or (parsed.hostname or '').lower().removeprefix('www.')
            != (origine.hostname or '').lower().removeprefix('www.')):
        return None
    if parsed.path.rstrip('/') == origine.path.rstrip('/'):
        return None
    if re.search(r'\.(?:pdf|mp3|mp4|m3u8|webm)$', parsed.path, re.I):
        return None
    return parsed._replace(fragment='', query='').geturl()


def source_media(url):
    return next((source for source in SOURCES_RADIO_TV if lien_media(url, source)), None)


def decouvrir_liens_media(body, source, personnes):
    liens, personnes_vues = [], set()
    for href, titre_html in re.findall(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', body, re.I | re.S):
        titre = re.sub(r'\s+', ' ', unescape(re.sub('<[^>]+>', ' ', titre_html))).strip()
        url = lien_media(href, source)
        if not url:
            continue
        candidats = [nom for nom in personnes if normaliser(nom) in normaliser(titre)]
        candidats.extend(nom for nom in mentions(titre) if nom in personnes and nom not in candidats)
        if len(candidats) != 1 or not type_intervention(titre, url):
            continue
        nom = candidats[0]
        if nom in personnes_vues:
            continue
        liens.append((url, nom))
        personnes_vues.add(nom)
        if len(liens) >= MAX_LIENS_PAR_SOURCE_MEDIA:
            break
    return liens

def lire_support(nom, url, body):
    racines = [(n, r) for n, r in CAMPAGNES.items()] + [('Jean-Luc Mélenchon', 'https://melenchon.fr/')]
    media = source_media(url)
    campagne = any(n == nom and lien_officiel(url, root) for n, root in racines)
    if not campagne and not media:
        raise ValueError('Domaine de campagne ou média autorisé requis')
    parser = TextePrincipal(); parser.feed(body)
    texte = parser.texte()
    # Certains programmes composent leur <main> de dizaines de petites fiches
    # <article>. Le premier encadré n'est alors pas le document complet.
    if parser.nombre_articles > 1 and re.search(r'/(programme|projet)/', url):
        texte = re.sub(r'\s+', ' ', ' '.join(parser.main)).strip()
        texte = re.split(r'Vos avis\s*[.]?', texte, maxsplit=1, flags=re.I)[0].strip()
    if len(texte.split()) < 200:
        raise ValueError('Texte intégral ou transcription insuffisante')
    meta = Metadonnees(); meta.feed(body)
    article = donnees_article(meta, url)
    titre = meta.meta.get('og:title') or article.get('headline') or ''
    if campagne and nom in ('Marine Le Pen', 'Fabien Roussel'):
        author = article.get('author', {})
        author = author.get('name', '') if isinstance(author, dict) else ''
        if nom not in mentions(titre + ' ' + str(author)):
            raise ValueError('Auteur personnel non établi sur le site de campagne')
    # Un espace de campagne est autorisé pour son titulaire, sans attribuer
    # les propos d'un invité ou d'un adversaire au candidat.
    if normaliser(nom) not in normaliser(texte + ' ' + titre):
        raise ValueError('Auteur du document non établi')
    format_intervention = type_intervention(titre, url)
    if media and not format_intervention:
        raise ValueError('Interview ou intervention non établie par le titre')
    date = meta.meta.get('article:published_time') or article.get('datePublished')
    if date:
        parsed = datetime.fromisoformat(date.replace('Z', '+00:00'))
        if parsed.year < 2026 or parsed.date() > datetime.now(timezone.utc).date():
            raise ValueError('Date hors campagne')
    elif media:
        raise ValueError('Date de publication du média non établie')
    reference = texte + ' ' + url + ' ' + titre
    campagne_courante = nom in CAMPAGNES and lien_officiel(url, CAMPAGNES[nom]) and re.search(r'/(programme|projet)/', url)
    if re.search(r'(?:programme|presidentielle).{0,30}2022', normaliser(reference[:1200])):
        raise ValueError('Ancien programme')
    if not media and not re.search(r'\b2027\b', reference) and not campagne_courante:
        raise ValueError('Document non rattaché à la campagne 2027')
    source_nom = media['nom'] if media else ('Nouvelle Énergie' if nom == 'David Lisnard' else f'Campagne de {nom}')
    nature = (
        f"Interview {media['type']} — résumé du texte publié par le média"
        if media and format_intervention == 'interview'
        else "Compte rendu média d’un meeting ou d’une intervention"
        if media
        else 'Synthèse de meeting ou intervention de campagne'
        if format_intervention == 'meeting'
        else 'Synthèse automatique de source primaire'
    )
    return {'candidat': nom, 'url': url, 'titre': titre or 'Publication de campagne',
            'empreinte': hashlib.sha256(texte.encode()).hexdigest(),
            'date_publication': date, 'texte': texte, 'source_nom': source_nom,
            'type_source': 'media' if media else 'campagne',
            'type_intervention': format_intervention or 'publication',
            'nature': nature}

def actualiser_syntheses(anciennes, fetch, generate=None, personnes=None):
    maintenant = datetime.now(timezone.utc).isoformat()
    precedentes = {x['url']: x for x in anciennes}
    urls = {url: {'candidat': nom} for nom, url in SUPPORTS}
    racines = list(CAMPAGNES.items()) + [('Jean-Luc Mélenchon', 'https://melenchon.fr/')]
    personnes = list(dict.fromkeys(
        list(CAMPAGNES) + [nom for nom in personnes or [] if isinstance(nom, str) and nom]
    ))
    urls.update({url: {'candidat': x['candidat']} for url, x in precedentes.items()
                 if source_media(url) or any(
                     nom == x['candidat'] and lien_officiel(url, root)
                     for nom, root in racines
                 )})
    bilan = {
        'documents_examines': 0, 'accessibles': 0, 'syntheses': 0, 'reportes': 0,
        'sources_radio_television': len(SOURCES_RADIO_TV),
        'interventions_media_detectees': 0, 'interventions_media_accessibles': 0,
        'syntheses_media': 0, 'sources': {}, 'medias_surveilles': [],
    }

    def decouvrir_campagne(item):
        nom, root = item
        liens = []
        try:
            body = fetch(root)
            for href, titre in re.findall(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', body, re.I | re.S):
                if not re.search(r'meeting|congr[eè]s|convention|discours|programme|projet', unescape(re.sub('<[^>]+>', ' ', titre)) + href, re.I):
                    continue
                url = lien_officiel(href, root)
                if url and url.rstrip('/') != root.rstrip('/'):
                    liens.append((url, nom))
                if len(liens) >= 3: break
            return root, liens, None
        except Exception as exc:
            return root, liens, type(exc).__name__

    def decouvrir_media(source):
        try:
            return source, decouvrir_liens_media(fetch(source['url']), source, personnes), None
        except Exception as exc:
            return source, [], type(exc).__name__

    with ThreadPoolExecutor(max_workers=8) as pool:
        resultats_media = list(pool.map(decouvrir_media, SOURCES_RADIO_TV))
        resultats_campagne = list(pool.map(decouvrir_campagne, racines))
    for source, liens, erreur in resultats_media:
        bilan['sources'][source['url']] = {'ok': erreur is None}
        if erreur:
            bilan['sources'][source['url']]['erreur'] = erreur
        for url, nom in liens:
            urls.setdefault(url, {'candidat': nom})
    for root, liens, erreur in resultats_campagne:
        bilan['sources'][root] = {'ok': erreur is None}
        if erreur:
            bilan['sources'][root]['erreur'] = erreur
        for url, nom in liens:
            urls.setdefault(url, {'candidat': nom})
    bilan['interventions_media_detectees'] = sum(
        1 for url in urls if source_media(url)
    )

    def lire(item):
        url, details = item
        try:
            with delai_reel(35):
                return url, lire_support(details['candidat'], url, fetch(url)), None
        except (Exception, DelaiDepasse) as exc:
            return url, None, type(exc).__name__

    rediger = generate
    limite = time.monotonic() + 600
    limite_lecture = time.monotonic() + 240
    resultat = []
    try:
        # Ne pas placer delai_reel (signal POSIX) dans un worker.
        for entree in list(urls.items())[:MAX_DOCUMENTS]:
            if time.monotonic() >= limite_lecture:
                break
            url, support, erreur = lire(entree)
            bilan['documents_examines'] += 1
            old = precedentes.get(url)
            if not support:
                bilan['sources'][url] = {'ok': False, 'erreur': erreur}
                if old:
                    resultat.append(dict(old, verification_differee=True))
                continue
            bilan['accessibles'] += 1
            bilan['sources'][url] = {'ok': True}
            if support['type_source'] == 'media':
                bilan['interventions_media_accessibles'] += 1
            if old and old.get('empreinte') == support['empreinte'] and old.get('paragraphes'):
                resultat.append(dict(old, source_nom=support['source_nom'],
                    type_source=support['type_source'],
                    type_intervention=support['type_intervention'],
                    nature=support['nature'], dernier_controle_utc=maintenant,
                    verification_differee=False))
                continue
            # Un programme sans date n'est pas transformé en annonce nouvelle.
            connu = url in dict((u, n) for n, u in SUPPORTS) or bool(old)
            if not support['date_publication'] and not connu:
                bilan['reportes'] += 1
                continue
            if (generate is None and os.environ.get('RESUMES_LOCAUX') != '1') or time.monotonic() >= limite:
                bilan['reportes'] += 1
                continue
            texte, partiel = extrait_pertinent(support['titre'], support['texte'])
            preuve = '\n'.join((
                support['candidat'], support['source_nom'],
                support['type_intervention'], support['titre'], texte,
            ))
            try:
                with delai_reel(max(1, limite-time.monotonic())):
                    if rediger is None: rediger = moteur(campagne=True)
                    resume = rediger(preuve)
                if (raison_rejet(resume, preuve) or support['candidat'] not in mentions(resume)
                        or not resume.rstrip().endswith(('.', '!', '?'))):
                    raise ValueError('Résumé incohérent')
                support.pop('texte')
                titre_resume = (
                    "Propos et réponses" if support['type_intervention'] == 'interview'
                    else "Messages et propositions du meeting"
                    if support['type_intervention'] == 'meeting'
                    else "Propositions présentées"
                )
                details = resume.split('\n\n', 1)
                paragraphes = (
                    [
                        {'titre': titre_resume, 'texte': details[0]},
                        {
                            'titre': (
                                'Nuances, contexte et limites'
                                if support['type_source'] == 'media'
                                else 'Mise en œuvre et points non précisés'
                            ),
                            'texte': details[1],
                        },
                    ]
                    if len(details) == 2
                    else [{'titre': titre_resume, 'texte': resume}]
                )
                support.update(paragraphes=paragraphes,
                    version=VERSION, dernier_controle_utc=maintenant,
                    date_evenement=support['date_publication'] if support['type_source'] == 'campagne' else None,
                    evolution=(
                        'Texte accessible résumé par la veille ; cela ne signifie pas une nouvelle position politique.'
                        if support['type_source'] == 'media'
                        else 'Document nouveau ou modifié dans la veille ; nouveauté politique non établie.'
                    ),
                    limite=(
                        f"Résumé du texte accessible publié par {support['source_nom']} ; "
                        "ce n’est pas nécessairement une transcription intégrale. "
                        "Les propos restent attribués à la personne identifiée dans la source ; "
                        "faisabilité non évaluée."
                        if support['type_source'] == 'media'
                        else "Propositions de campagne attribuées à leur source, sans validation indépendante de leur faisabilité."
                    ) +
                    (' Source longue : seuls des passages ont été traités.' if partiel else ''))
                if old:
                    support['evolution'] = ('Texte source modifié depuis le contrôle du '
                        + str(old.get('dernier_controle_utc', 'passage précédent'))[:10]
                        + '. Synthèse actualisée ; la nouveauté de chaque proposition reste à établir.')
                resultat.append(support)
            except (Exception, DelaiDepasse):
                bilan['reportes'] += 1
                # Ne jamais publier l'ancien résumé comme celui d'un texte modifié.
                if rediger is not None and hasattr(rediger, 'close'):
                    rediger.close(); moteur.cache_clear(); rediger = None
    finally:
        if generate is None and rediger is not None and hasattr(rediger, 'close'):
            rediger.close(); moteur.cache_clear()
    visites = set(bilan['sources'])
    resultat.extend(dict(x, verification_differee=True) for url, x in precedentes.items()
                    if url in urls and url not in visites)
    bilan['syntheses'] = len(resultat)
    bilan['syntheses_media'] = sum(1 for x in resultat if x.get('type_source') == 'media')
    bilan['medias_surveilles'] = [
        {
            'nom': source['nom'],
            'url': source['url'],
            'ok': bilan['sources'].get(source['url'], {}).get('ok') is True,
            'erreur': bilan['sources'].get(source['url'], {}).get('erreur'),
        }
        for source in SOURCES_RADIO_TV
    ]
    return resultat, bilan
