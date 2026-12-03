"""Static, private read-only view of an existing Family plan."""
from __future__ import annotations

from datetime import datetime
from html import escape


WORDS = {
    'en': {
        'title': 'Family activity overview',
        'notice': 'Calendar changes shown here are proposals. No calendar changes were made.',
        'existing': 'Already in Family Calendar',
        'proposed': 'Suggested calendar changes',
        'review': 'Needs review',
        'personal_group': 'Personally verified activities',
        'team': 'Team activities – not yet confirmed',
        'other_candidates': 'Other uncertain candidates',
        'private_details': 'Review the private report for details.',
        'not_confirmed': 'Not confirmed',
        'TEAM_ACTIVITY_NOT_CONFIRMED': 'Team match only; personal participation is not confirmed.',
        'TEAM_ACTIVITY_TYPE_UNSUPPORTED': 'Team match only; activity type is unsupported and personal participation is not confirmed.',
        'empty': 'No activities in this group.',
        'date': 'Date and time', 'activity': 'Activity', 'child': 'Child',
        'place': 'Place', 'source': 'Source', 'action': 'Planned action',
        'reason': 'Reason', 'original': 'Original source title',
        'source_label': 'Calendar', 'unknown': 'Not available',
        'global_hold': 'The read was incomplete. Review the source before using this plan.',
        'candidates': 'Uncertain source candidates (not personal activities):',
        'TITLE_UNCLASSIFIED': 'Activity type could not be confirmed.',
        'CANCELLED_TITLE_UNBOUND': 'Cancellation has no verified owned copy.',
        'SOURCE_UID_CONFLICT': 'The source identity conflicts with another activity.',
        'SOURCE_DUPLICATE': 'The same source activity appeared more than once.',
        'POSSIBLE_CROSS_SOURCE_DUPLICATE': 'Possible duplicate across sources; review manually.',
        'DESTINATION_AMBIGUOUS': 'An existing Family copy cannot be matched exactly.',
        'COPY_IDENTITY_CONFLICT': 'Family copy identity conflicts with this source.',
        'DESTINATION_UNVERIFIED': 'Family destination identity could not be verified.',
        'SOURCE_IDENTITY_UNVERIFIED': 'Source or child binding could not be verified.',
        'CHILD_BINDING_CONFLICT': 'The copy is bound to different children.',
        'COPY_UNVERIFIED': 'The existing Family copy could not be verified.',
        'COPY_CANCELLED_NO_RECREATE': 'The Family copy is cancelled; recreation needs review.',
        'NO_WITHOUT_COPY': 'A declined invitation has no verified Family copy.',
        'NO_BINDING_UNVERIFIED': 'The decline is not bound to this exact Family copy.',
        'PRODUCTION_BINDING_CONFLICT': 'An older copy binding conflicts with this activity.',
        'PRODUCTION_COPY_UNVERIFIED': 'An older production copy could not be verified.',
        'PRODUCTION_SOURCE_CHANGED': 'The older production source identity changed.',
        'EXISTING_PRODUCTION_OWNED': 'An older production-owned copy exists; no change is allowed.',
        'INCOMPLETE_READ': 'Source or Family destination was not read completely.',
        'FAMILY_DESTINATION_INCOMPLETE': 'Family destination was not read completely.',
        'CALENDAR_READ_INCOMPLETE': 'Calendar source was not read completely.',
        'NO_MATCH_COMPLETE': 'No matching Family copy was found; creation is proposed.',
        'EXACT_COPY': 'This activity already has an exact Family copy.',
        'LANGUAGE_CHANGE_DEFERRED': 'The existing Family copy is unchanged after a language change.',
    },
    'sv': {
        'title': 'Familjens aktivitetsöversikt',
        'notice': 'Kalenderändringarna här är förslag. Inga kalenderändringar har utförts.',
        'existing': 'Finns redan i familjekalendern',
        'proposed': 'Föreslagna kalenderändringar',
        'review': 'Behöver granskas',
        'personal_group': 'Personligt verifierade aktiviteter',
        'team': 'Lagaktiviteter – ännu inte bekräftade',
        'other_candidates': 'Övriga osäkra kandidater',
        'private_details': 'Granska den privata rapporten för detaljer.',
        'not_confirmed': 'Inte bekräftad',
        'TEAM_ACTIVITY_NOT_CONFIRMED': 'Endast lagträff; personligt deltagande är inte bekräftat.',
        'TEAM_ACTIVITY_TYPE_UNSUPPORTED': 'Endast lagträff; aktivitetstypen stöds inte och personligt deltagande är inte bekräftat.',
        'empty': 'Inga aktiviteter i denna grupp.',
        'date': 'Datum och tid', 'activity': 'Aktivitet', 'child': 'Barn',
        'place': 'Plats', 'source': 'Källa', 'action': 'Planerad åtgärd',
        'reason': 'Orsak', 'original': 'Originaltitel',
        'source_label': 'Kalender', 'unknown': 'Saknas',
        'global_hold': 'Läsningen var ofullständig. Granska källan innan planen används.',
        'candidates': 'Osäkra källkandidater (inte personliga aktiviteter):',
        'TITLE_UNCLASSIFIED': 'Aktivitetstypen kan inte bekräftas.',
        'CANCELLED_TITLE_UNBOUND': 'Inställelsen saknar verifierad ägd kopia.',
        'SOURCE_UID_CONFLICT': 'Källidentiteten står i konflikt med en annan aktivitet.',
        'SOURCE_DUPLICATE': 'Samma källaktivitet förekommer flera gånger.',
        'POSSIBLE_CROSS_SOURCE_DUPLICATE': 'Möjlig dubblett mellan källor; granska manuellt.',
        'DESTINATION_AMBIGUOUS': 'Befintlig Family-kopia kan inte matchas exakt.',
        'COPY_IDENTITY_CONFLICT': 'Family-kopians identitet står i konflikt med källan.',
        'DESTINATION_UNVERIFIED': 'Family-målets identitet kunde inte verifieras.',
        'SOURCE_IDENTITY_UNVERIFIED': 'Källans eller barnets bindning kunde inte verifieras.',
        'CHILD_BINDING_CONFLICT': 'Kopian är bunden till andra barn.',
        'COPY_UNVERIFIED': 'Den befintliga Family-kopian kunde inte verifieras.',
        'COPY_CANCELLED_NO_RECREATE': 'Family-kopian är inställd; nytt skapande kräver granskning.',
        'NO_WITHOUT_COPY': 'En avböjd kallelse saknar verifierad Family-kopia.',
        'NO_BINDING_UNVERIFIED': 'Avböjandet är inte knutet till exakt denna Family-kopia.',
        'PRODUCTION_BINDING_CONFLICT': 'En äldre kopiebindning står i konflikt med aktiviteten.',
        'PRODUCTION_COPY_UNVERIFIED': 'En äldre produktionskopia kunde inte verifieras.',
        'PRODUCTION_SOURCE_CHANGED': 'Den äldre produktionskällans identitet har ändrats.',
        'EXISTING_PRODUCTION_OWNED': 'En äldre produktionsägd kopia finns; ingen ändring tillåts.',
        'INCOMPLETE_READ': 'Källan eller Family-målet lästes inte fullständigt.',
        'FAMILY_DESTINATION_INCOMPLETE': 'Family-målet lästes inte fullständigt.',
        'CALENDAR_READ_INCOMPLETE': 'Kalenderkällan lästes inte fullständigt.',
        'NO_MATCH_COMPLETE': 'Ingen motsvarande familjekopia hittades; skapande föreslås.',
        'EXACT_COPY': 'Aktiviteten har redan en exakt familjekopia.',
        'LANGUAGE_CHANGE_DEFERRED': 'Den befintliga familjekopian ändras inte vid språkbyte.',
    },
}


def _stamp(value, unknown: str) -> str:
    try:
        if isinstance(value, dict):
            value = value['dateTime'] if 'dateTime' in value else value['date']
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return parsed.strftime('%Y-%m-%d %H:%M') if 'T' in str(value) else parsed.strftime('%Y-%m-%d')
    except (KeyError, TypeError, ValueError):
        return unknown


def render_overview(summary: dict, details: dict, language: str,
                    calendars: tuple[tuple[str, str], ...],
                    children: tuple[tuple[str, str], ...] = ()) -> str:
    """Render only local HTML; all source text is escaped and no IDs are linked."""
    if language not in WORDS:
        raise ValueError('OVERVIEW_LANGUAGE_INVALID')
    words = WORDS[language]
    source_names = {calendar_id: f"{words['source_label']} {index}"
                    for index, (calendar_id, _) in enumerate(calendars, 1)}
    child_names = dict(children)
    groups = {'existing': [], 'proposed': [], 'review': [], 'team': []}

    def reason(value):
        return words.get(value, words['review']) if value else ''

    def add(group, item, *, unclassified=False):
        source = source_names.get(item.get('source_calendar_id'),
                                  item.get('source_type') or words['unknown'])
        ids = item.get('child_ids') or [item.get('child_id')]
        child = ', '.join(str(child_names.get(child_id, child_id))
                          for child_id in ids if child_id) or words['unknown']
        projection = item.get('projection') or {}
        title = item.get('original_title') or words['unknown']
        family_title = projection.get('summary') if not unclassified else None
        activity = (f"<strong>{escape(str(family_title))}</strong><br>"
                    if family_title else '') + escape(str(title))
        description = projection.get('description') if not unclassified else None
        if description:
            activity += '<p class="note">' + escape(str(description)) + '</p>'
        start = _stamp(item.get('start'), words['unknown'])
        end = _stamp(item.get('end'), words['unknown'])
        when = start if end == words['unknown'] else f'{start} – {end}'
        cells = (when, activity, escape(str(child)),
                 escape(str(item.get('location') or words['unknown'])),
                 escape(str(source)),
                 escape(words['not_confirmed'] if item.get('action') == 'NOT_CONFIRMED'
                        else str(item.get('action') or 'HOLD')),
                 escape(reason(item.get('reason'))))
        headings = tuple(words[key] for key in ('date', 'activity', 'child', 'place',
                                                'source', 'action', 'reason'))
        groups[group].append('<tr>' + ''.join(
            f'<td data-label="{escape(label)}">{cell}</td>'
            for label, cell in zip(headings, cells)) + '</tr>')

    for item in details.get('activities', ()):  # planned rows from exact identities
        action = item.get('action')
        group = ('existing' if action == 'REUSE' else
                 'proposed' if action in {'CREATE', 'UPDATE', 'CANCEL'} else 'review')
        add(group, item)
    for item in details.get('unclassified', ()):  # verified source, uncertain title
        add('review', item, unclassified=True)
    for item in details.get('team_activities', ()):  # display only, never planned
        add('team', item, unclassified=True)

    sections = [f'<h2>{escape(words["personal_group"])}</h2>']
    headings = tuple(words[key] for key in ('date', 'activity', 'child', 'place',
                                            'source', 'action', 'reason'))
    for key in ('existing', 'proposed', 'review', 'team'):
        body = ''.join(groups[key])
        sections.append(f'<section><h2>{escape(words[key])} ({len(groups[key])})</h2>' +
                        ('<table><thead><tr>' + ''.join(
                            f'<th>{escape(heading)}</th>' for heading in headings) +
                         '</tr></thead><tbody>' + body + '</tbody></table>'
                         if body else f'<p>{escape(words["empty"])}</p>') + '</section>')
    other_count = int(summary.get('other_uncertain_candidates',
                                  len(details.get('unclassified', ()))))
    sections.append('<section><h2>' + escape(words['other_candidates']) +
                    f' ({other_count})</h2><p>' + escape(words['private_details']) +
                    '</p></section>')
    if summary.get('status') == 'HOLD':
        sections.insert(0, '<p class="hold">' + escape(words['global_hold']) +
                        ' ' + escape(reason(summary.get('reason'))) + '</p>')
    if summary.get('uncertain_candidates') is not None:
        sections.insert(0, '<p class="notice">' + escape(words['candidates']) + ' ' +
                        str(int(summary['uncertain_candidates'])) + '</p>')
    return ('<!doctype html><html lang="' + language + '"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="referrer" content="no-referrer">'
            '<title>' + escape(words['title']) + '</title>'
            '<style>body{font:16px system-ui;max-width:1100px;margin:2rem auto;padding:0 1rem}'
            'table{width:100%;border-collapse:collapse}th,td{padding:.6rem;text-align:left;'
            'vertical-align:top;border-bottom:1px solid #ccc}section{margin-top:2rem}'
            '.notice,.hold{padding:1rem;background:#f5f0db}.note{white-space:pre-wrap}'
            '@media(max-width:700px){body{margin:1rem auto}table,tbody,tr,td{display:block}'
            'thead{display:none}tr{border:1px solid #ccc;margin:0 0 1rem;padding:.4rem}'
            'td{border:0;padding:.35rem;overflow-wrap:anywhere}'
            'td:before{content:attr(data-label);display:block;font-weight:700}}'
            '</style></head><body><h1>' + escape(words['title']) + '</h1>'
            '<p class="notice">' + escape(words['notice']) + '</p>'
            + ''.join(sections) + '</body></html>')
