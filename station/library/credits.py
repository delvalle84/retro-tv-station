"""Director and cast of a title, as the database keeps them and the dashboard gets them."""

from __future__ import annotations

import json
import re

# Names only, not the parts they play: a search for Dracula shouldn't find every film with a Dracula in it.
BY_NAME = ("EXISTS (SELECT 1 FROM json_tree(m.credits) j WHERE j.type = 'text' AND j.value LIKE :q "
           "AND (j.path = '$.director' OR (j.key = 0 AND j.path LIKE '$.cast[%')))")


def for_dashboard(text: str | None) -> dict | None:
    """Only what's expected, and links built here from ids: the database can come from a restored backup."""
    try:
        d = json.loads(text or "null")
        if not isinstance(d, dict):
            return None
        links = []
        if re.fullmatch(r"Q\d{1,12}", str(d.get("wikidata") or "")):      # Wikidata forwards to the article, whatever it's called
            links.append({"name": "Wikipedia", "url": f"https://www.wikidata.org/wiki/Special:GoToLinkedPage/enwiki/{d['wikidata']}"})
        if re.fullmatch(r"(movie|tv)/\d{1,10}(/season/\d{1,4}/episode/\d{1,4})?", str(d.get("tmdb") or "")):
            links.append({"name": "TMDB", "url": f"https://www.themoviedb.org/{d['tmdb']}"})
        return {"director": [str(x) for x in d.get("director") or []][:3],
                "cast": [[str(x[0]), str(x[1])] for x in d.get("cast") or [] if len(x) == 2][:8], "links": links}
    except (ValueError, TypeError, KeyError):
        return None
