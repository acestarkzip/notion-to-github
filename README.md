# SSS Robotics | Notion-to-GitHub Publishing Pipeline

A Python and GitHub Actions workflow for converting Notion technical documentation into version-controlled Markdown and publishing it to the SSS Robotics website.

## Capabilities

- Export technical articles and media from Notion.
- Organize documents by year and month.
- Maintain generated article indexes.
- Generate SEO metadata and submit supported URLs through IndexNow.
- Translate new or updated Korean documents into English using the OpenAI Responses API, when configured.
- Reuse cached translations and preserve manually translated documents.

## Setup

1. Create a Notion integration at [Notion Developers](https://www.notion.so/my-integrations).
2. Connect the integration to the source database and obtain its database ID.
3. Ensure the database uses the expected title and date properties. The default property names are `제목` (Title) and `날짜` (Date); adjust the configuration in `update_readme.py` if needed.
4. Configure the repository's Actions secrets:

| Secret | Purpose |
| --- | --- |
| `NOTION_TOKEN` | Notion integration credential |
| `NOTION_DATABASE_ID` | Source database identifier |
| `OPENAI_API_KEY` | Optional English translation credential |

Never commit credentials. Korean content publishing does not require the optional OpenAI translation key.

## Automation and deployment

The workflow supports scheduled and manual execution. Review the actual workflow configuration before enabling or changing schedules.

- [Timing configuration guide](./docs/TIME_SETTING_GUIDE.md)
- [Upstream setup guide](https://github.com/Dylan-yoon/notion-to-github/wiki)

Grant only the repository and workflow permissions necessary for the intended publishing operation. Before running a deployment, confirm the target branch, allowed content paths, and production safeguards. Do not allow content automation to overwrite website application code or backend configuration.

English translations are cached under `.translations/en/` in the website repository. Existing manually translated documents are excluded from automatic translation where configured.

## Repository structure

| Path | Purpose |
| --- | --- |
| `update_readme.py` | Notion export and document generation |
| `translate_english.py` | English translation |
| `build_seo.py` | SEO generation |
| `indexnow_submit.py` | Search engine submission |
| `editorial_style.py` | Content formatting |
| `normalize_navigation.py` | Navigation normalization |
| `tests/` | Automated checks |
| `.github/workflows/` | Workflow configuration |

## License and attribution

Based on the [Notion-to-GitHub template by Dylan-yoon](https://github.com/Dylan-yoon/notion-to-github). See [LICENSE](./LICENSE) for the applicable license.

## Generated document index

The following markers are reserved for automated index generation.

<!-- Daily Link Start -->

<!-- Daily Link End -->

<!-- TIL_LIST_START -->

<!-- TIL_LIST_END -->
