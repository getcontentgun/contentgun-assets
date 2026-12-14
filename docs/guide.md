# GET /v1/guide

What the calling tenant can do with its templates, as examples: every bundle with its example
carousel, and every template with its description and its sample texts. The tool `guide` of the
remote MCP server hands it to Claude, which answers a question for help with example requests
taken from it, see [mcp/remote.md](mcp/remote.md#tools).

## Request

**Method:** `GET`
**Auth:** `Authorization: Bearer <key>`

## Responses

| Status | Body | Description |
|--------|------|-------------|
| `200` | see below | The guide |
| `401` | `{"ok": false, "error": "Unauthorized."}` | Missing or wrong key |

```json
{
  "ok": true,
  "bundles": [
    {
      "name": "demo",
      "description": "A neutral demo bundle: slate cards with an amber accent, Space Grotesk headlines, Inter text and JetBrains Mono code.",
      "carousel": {
        "prompt": "Erstelle mit ContentGun ein Karussell mit 5 Folien.\nTitelfolie: Drei Gewohnheiten für bessere Beiträge.\nThema: Arbeitsweise\nDazwischen drei Folien, je eine Gewohnheit. Die Texte schreibst du selbst.\nSchlussfolie: Klein anfangen, regelmäßig liefern.\nGib es mir auch als PDF.",
        "slides": [
          {
            "template": "demo/carousel-cover",
            "fields": {
              "topic": "Arbeitsweise",
              "headline": "Drei Gewohnheiten für bessere Beiträge.",
              "subline": "Und wie du sie in deinen Alltag holst."
            },
            "icon_name": null
          },
          {
            "template": "demo/carousel-content",
            "fields": {
              "headline": "Erst das Ziel, dann der Text",
              "body": "Wer vor dem Schreiben festlegt, was ein Beitrag erreichen soll, braucht weniger Runden in der Abstimmung und trifft den Ton schneller."
            },
            "icon_name": null
          },
          {
            "template": "demo/carousel-content",
            "fields": {
              "headline": "Ein Gedanke pro Folie",
              "body": "Jede Folie trägt genau eine Aussage. Was nicht hineinpasst, bekommt eine eigene Folie oder fällt weg."
            },
            "icon_name": null
          },
          {
            "template": "demo/carousel-content",
            "fields": {
              "headline": "Feste Zeiten statt Eingebung",
              "body": "Ein Termin pro Woche für Ideen und einer fürs Schreiben: So entstehen Beiträge auch in vollen Wochen."
            },
            "icon_name": null
          },
          {
            "template": "demo/carousel-closing",
            "fields": {
              "headline": "Klein anfangen, regelmäßig liefern.",
              "cta": "Welche Gewohnheit probierst du als Erstes aus?"
            },
            "icon_name": null
          }
        ]
      }
    }
  ],
  "templates": [
    {
      "id": "demo/card",
      "bundle": "demo",
      "description": "Slate card: an amber bar above a large left-aligned headline, a subline under it, and the handle in the header row.",
      "accepts_image": false,
      "samples": {
        "headline": "Gute Vorlagen sparen jede Woche Stunden.",
        "subline": "Text rein, fertige Karte raus.",
        "handle": "@contentgun"
      }
    },
    {
      "id": "demo/card-image",
      "bundle": "demo",
      "description": "Card on a full-bleed background image under a slate gradient: the headline and subline at the bottom, the handle in the header row. Without an image it uses the bundle's fallback image.",
      "accepts_image": true,
      "samples": {
        "headline": "Ein Bild trägt die Stimmung, die Zeile die Aussage.",
        "subline": "Das Bild kommt mit der Anfrage.",
        "handle": "@contentgun"
      }
    },
    {
      "id": "demo/carousel-closing",
      "bundle": "demo",
      "description": "Last carousel slide: an amber bar, the resolution headline, the call-to-action question, and the header row with handle and pagination.",
      "accepts_image": false,
      "samples": {
        "headline": "Klein anfangen, regelmäßig liefern.",
        "cta": "Welche Gewohnheit probierst du als Erstes aus?",
        "pagination": "5/5",
        "handle": "@contentgun"
      }
    },
    {
      "id": "demo/carousel-content",
      "bundle": "demo",
      "description": "Carousel content slide: an amber bar, the headline, body text, an optional image or icon under it, and the header row with handle and pagination. An icon is drawn in amber, or with icon_color 'text' in the text color; an image is shown as sent.",
      "accepts_image": true,
      "samples": {
        "headline": "Erst das Ziel, dann der Text",
        "body": "Wer vor dem Schreiben festlegt, was ein Beitrag erreichen soll, braucht weniger Runden in der Abstimmung und trifft den Ton schneller.",
        "pagination": "2/5",
        "handle": "@contentgun"
      }
    },
    {
      "id": "demo/carousel-cover",
      "bundle": "demo",
      "description": "First carousel slide: the topic in an amber label, the hook headline, a subline, the handle in the header row and an amber swipe button at the bottom right.",
      "accepts_image": false,
      "samples": {
        "headline": "Drei Gewohnheiten für bessere Beiträge.",
        "topic": "Arbeitsweise",
        "subline": "Und wie du sie in deinen Alltag holst.",
        "handle": "@contentgun"
      }
    },
    {
      "id": "demo/code",
      "bundle": "demo",
      "description": "Code card: an amber bar, the headline, and under it the code in a dark window with an optional file name in the window's bar, highlighted in the bundle's colors. The code comes as code with its language, a short name such as python, javascript or bash, and optionally line_numbers and highlight_lines. At most 14 lines of 48 columns, so cut the snippet down to the lines that make the point.",
      "accepts_image": false,
      "samples": {
        "headline": "Eine Karte, ein Aufruf",
        "filename": "render.py",
        "handle": "@contentgun"
      }
    },
    {
      "id": "demo/quote",
      "bundle": "demo",
      "description": "Quote card for testimonials, customer voices and quotes from talks: an amber quotation mark, an optional headline as the hook, the quote, and under it the author with role or source and an optional round portrait from the image. Send the quote without quotation marks; the card draws its own.",
      "accepts_image": true,
      "samples": {
        "headline": "Vier Stunden pro Woche gespart",
        "quote": "Seit wir unsere Karten aus Vorlagen bauen, geht kein Beitrag mehr in die dritte Abstimmungsrunde.",
        "author": "Maria Beispiel",
        "role": "Leiterin Marketing, Beispiel GmbH",
        "handle": "@contentgun"
      }
    }
  ]
}
```

## Example

```
curl -s -H "Authorization: Bearer $API_KEY" http://127.0.0.1:8010/v1/guide
```

## Notes

- The guide covers the bundles and templates that [`GET /v1/templates`](templates-list.md) lists for the same key, in the same order: the bundles by name, the templates by id. The example above is what the one tenant of a fresh clone gets. What a render request needs, the formats, fields, limits and icons, comes from that route.
- `samples` is the `[samples]` table of the template's `template.toml`, which [`GET /v1/debug/html`](debug-html.md) shows as its preview. The listing leaves it out, and the render endpoint never falls back to it. `accepts_image` says whether the template takes a picture, as in the listing.
- `carousel` is the example carousel of the bundle's `guide.toml`, see [Template bundles](bundles/README.md#guidetoml), with the request that makes it as `prompt`; a bundle without the file has `null`. The slides come in order, a `carousel-cover`, one or more `carousel-content` and a `carousel-closing`, each with the id of its template, its fields as the file gives them, and `icon_name`, an icon of the bundle's set or `null`. The service checked every slide like a render request when it loaded the bundle.
- The slides of an example carousel usually carry neither pagination nor handle: whoever renders the carousel numbers the slides and sets the handle, as the MCP tool `render_carousel` does.
