# Ontology changelog

Release notes moved out of the README. They are in the order changes were made, not strictly by version number. The current version is in `ontology/ontology.json`.

## Version 1.15.16 changes

- **A bare "how do I sign up" now finds Career Ascent.** Before, a visitor on the chat bot who asked "How should I sign up" matched no concept, so MCP returned `out_of_scope` and the bot gave the off-topic refusal. `career_ascent` now has generic sign-up phrases ("sign up", "sign me up", "how do i enroll", "how do i register", "enroll me"), the same destination as the existing Career Circles sign-up phrases.
- **Mentor, volunteer, donor and school sign-ups stay with their own concepts.** MCP drops a short phrase that sits inside another concept's longer phrase, so "sign up to mentor / as a mentor / to be a mentor" on `career_mentor`, the volunteer and donation equivalents, and "sign up my school" on `partnership` keep those questions off Career Ascent. "sign up for LinkedIn" is on `linkedin_profile` for the same reason.
- **Known gap:** "sign up for the newsletter" also matches Career Ascent, since the ontology has no newsletter concept.
- Regression and negative cases added for these questions. Version bump so MCP's cached plans are not served under 1.15.15.

## Version 1.15.15 changes: slim catalog version 2

- **Feelings-only edges are compact in the slim catalog.** The 326 Feelings-API-only `illustrates` edges were a third of `/api/ontology/catalog`, though no matching code reads more than their two ends. Catalog version 2 sends them as `feelings_api_edges` (`[subject, object]` pairs) and their intent vocabulary as `feeling_intents`. The slim catalog drops from about 264 KB to 210 KB. The full ontology and the Feelings API are unchanged.
- **Needs mcp with `expand_feelings_edges` deployed first.** MCP rebuilds the pairs as feelings-only edges, so generic expansion still skips them and linked pairs (which stop needless clarifying questions) are identical; checked with MCP's own code. An older MCP would lose those pairs.
- **Fixes feeling intents.** Version 1 kept only the two retrieval flags on each edge and dropped `intent_tags`, so MCP's intent vocabulary was empty and it discarded every intent the model chose; the Feelings API always ranked frameworks without one. `feeling_intents` restores the 34 tags, so intent-aware ranking (`emotion_concept_mapping.ranking_policy.stage_3`) now takes effect.
- **Search domains and quick links are in the catalog.** Catalog version 2 also carries `domains` (search-enabled only: domain, manual_only, associated concepts) and `quick_links`, so MCP refreshes with one request and one ETag covers everything it reads; it answers 304 when nothing changed. Before, MCP asked `/ontology/domains` and `/ontology/quick-links` separately on every refresh. Those routes are unchanged.
- Version bump so MCP's cached plans, which carry no intent, are not reused.

## Version 1.15.14 changes

Stale-content pass, checked against the website repo, the wiki repo, the mcp code and the production Dataverse schema (read-only).

- **sujeeth.org associations:** `career_ascent`, `base_camp`, `mentor_handbook` and the new `ask_the_foundation` are associated with sujeeth.org (the home page describes Career Ascent and the Mentor Handbook). Before this, website search never ran for them. Run `index/retag` for sujeeth.org after deploy so existing pages pick up the tags.
- **New class `ask_the_foundation`:** the chat assistant on sujeeth.org and the portal. It has a wiki page and Career Ascent activities rely on it, but questions about it matched nothing. Linked to Career Ascent (`uses`) and to interviewing and resume practice (`supports`), marked `needs_confirmation`.
- **Wiki page names in `framework_sources`** were all out of date (for example "Grit and Perseverance", "Purpose Driven Approach"). Now match the wiki: Dare To Lead, Grit, Mindset, Start with Why, Working Out Loud, The Lean Startup, Focus on the Good Stuff, The Power of Regret. "Work Out Loud" corrected to "Working Out Loud".
- **Removed `cg_growth_mindset_page`:** the wiki now has a Mindset page.
- **Runtime notes:** the feelings routing and feelings-only edge filter were marked pending MCP work; MCP implements both. `retrieval_configuration.mcp` and every Dataverse mapping said the runtime binding was unresolved; they now name Career Compass and the read-only Backend connector (tool names are still discovered at runtime). `emotional_learning_domain_group` is now marked as read by no service.
- **Dataverse mappings for the online courses:** `suj_onlinecourse`, `suj_onlinecoursesection`, `suj_onlinecourseactivity` map to `career_ascent` and `mentor_handbook`; `suj_onlinecourseenrollment` and `suj_onlinecourseactivityprogress` are marked as individual student records that public agents never disclose. The donation and session schema gaps now say no such table was found.
- **Definitions:** `career_ascent` (sections, where it is taken, payment), `mentor_handbook` (an online course, not a document), `programs_portal` (Base Camp and the courses, not only books and volunteering). Course-for-mentors phrases added.
- **Persona stages:** prospective students now start from `career_ascent` and `base_camp`; current students and mentors include `ask_the_foundation`.
- **Stale audit text:** the relationship audit said every edge carries an explicit status, which stopped being true in 1.15.13. `cg_tag_precision` and `cg_past_stage_content` updated. `last_updated` set.
- A test that required the routing status to say "pending_mcp" now requires "implemented".

## Version 1.15.13 changes

A full review of ontology.json for conflicts, redundancy, coverage and findability.

- **Smaller file, same loaded data.** Removed the explicit `audit_status: consistent_with_current_definitions` from 806 edges. The loader already supplies it from `relationship_audit.edge_defaults`, so every pre-existing edge loads identically (checked edge by edge) and the slim catalog is unchanged. The file is about 45 KB smaller after the additions below.
- **Career Ascent in places that only knew circles.** `student` and `sujeeth_foundation` definitions, the student prospective stage goal, the `student.prospective -> student.current` and `student.current -> student.past` transitions, `default_persona.start_with`, `persona_inference.when_unclear_default` and `foundation_purpose.how_it_works` now include Career Ascent.
- **Graph coverage.** Career Ascent was linked only to the circle program, students and Base Camp. Added `supports` edges to the skills its sections teach: `resume_resource`, `linkedin_profile`, `networking`, `researching_people`, `interviewing`, `job_application_strategy`, `follow_up`. They are listed as `needs_confirmation` like the other product edges. `supports` does not expand search, so this changes the graph, not rankings.
- **Findability.** Added self-paced phrases to `career_ascent` ("study on my own", "at my own pace", "online career course", "without a mentor", "without a group" and others), so students who describe the course without naming it now match it.
- **False positives.** Replaced the bare `giving` alias on `donation` (it matched "giving feedback to my manager") with "giving to the Foundation", and the bare `contribute` and `contribution` aliases (they matched "contribute to my team") with "contribute to the Foundation" and "contribution to the Foundation". Replaced the bare `impact` alias on `impact_report` (it matched "what impact will this have on my resume") with "our impact", which keeps the home page's "Our Impact" wording tagged. This also addresses part of `cg_tag_precision`.
- **Stale records.** Removed the `cg_portal_concept` and `cg_right_kind_of_wrong_domain` content gaps, whose own text says they were fixed in 1.9.0 and 1.6.0.
- Version bump so MCP's cached plans (keyed by ontology version) are not served under 1.15.12.

## Version 1.15.12 changes

- Added the `career_ascent_course` quick link ("Sign up for Career Ascent", https://portal.sujeeth.org/ascent/), tied to the `career_ascent` concept, and listed it as an entry point for prospective students. MCP pins a quick link in the first result seat when the question names its concepts directly, so a student who asks how to sign up for a Career Circle now sees Career Ascent first. In 1.15.11 the question matched Career Ascent, but its page came back last, behind the Career Circles and Program Overview pages, and the agent answered from those.
- Pointed the "sign up / get involved" term at `career_ascent` for students (it pointed at `circle`), added `career_ascent` to its candidates, and updated the `cg_student_sign_up` gap to say Career Ascent now has a sign-up link and only circles still lack one.
- Rewrote the student prospective-stage note, which said there is no public sign-up link for students. It now says circles are joined through a partner school or club, and that Career Ascent can be joined directly.
- Version bump so MCP's cached plans (keyed by ontology version) are not served under 1.15.11.

## Version 1.15.11 changes

- Added sign-up phrases to `career_ascent` ("sign up for a career circle", "join a career circle", "enroll in", "apply for", "register for", "get into", "how do I join career circles"). A student asking how to sign up for a Career Circle now matches `career_ascent` (the longer sign-up phrase takes precedence over the plain "career circle" phrase), so the Career Ascent page is in the results and the agent can recommend it. Before this, those questions matched only the circle concepts. The phrases are specific to sign-up intent, so "What is a Career Circle?" and "Who runs a career circle?" still match only `career_circle_program`.
- Removed the bare `group` and `groups` aliases from `circle`, which matched unrelated questions such as "how do I get a group chat going on Discord". "my group" and the facilitation phrases from 1.15.9 stay, so "how can I get a group talking" still matches.
- Version bump so MCP's cached plans (keyed by ontology version) are not served for sign-up questions asked under 1.15.10.

## Version 1.15.10 changes

- Renamed the `foundation_mcp` tool from "Sujeeth Foundation MCP Server" to "Career Compass". The id and URL are unchanged, and the old name is kept as an alias so questions that use it still match.
- Added the `product` class category and two products: `career_ascent` (the self-paced online course, for students) and `mentor_handbook` (the handbook for Career Circle mentors). Each is linked to the concepts it relates to, and listed in the student and mentor persona stages.
- Added `base_camp` as a product: the launching point for Career Circles, Career Ascent and the Mentor Handbook, linked to each with `hosts`, placed inside `programs_portal` (it is a page in the portal), and listed in the student and mentor current stages.
- The miner test now uses "alumni directory" as its example of a missing concept, since "career ascent" is now a concept.

## Version 1.15.9 changes

- Added `group`, `groups` and `my group` as aliases of `circle`, since a Career Circle is a group of students.
- Added query phrases to `circle` and `career_mentor` for facilitation questions ("get a group talking", "get my group to open up", "get everyone participating", "quiet group").
- Version bump so MCP's cached plans (keyed by ontology version) are not served for questions asked under 1.15.8.

## Version 1.15.8 changes

- Each tool now names its maker in `tool.provider` and says whether the Foundation owns it in `tool.foundation_owned`. YouSpot is from HubSpot, TealHQ and Indeed are independent companies, and only the Foundation MCP server is the Foundation's own. MCP passes both to the agent so it never calls a third-party tool the Foundation's.

## Version 1.15.7 changes

- Added the `tool` class category and four tools students connect or open themselves: `youspot` (its MCP server is at https://youspot.com/mcp), `teal`, `indeed` (the Indeed connector; ChatGPT has a similar app) and `foundation_mcp` (https://mcp.sujeeth.org/mcp). Each carries a `tool` object: `url`, `kind` (`app`, `mcp` or `connector`), `connect` (what the student does to start), `fit_when`, and where it applies `mcp_url` and `available_in`.
- Added the `helps_with` predicate (tool to skill, optional `weight` 0 to 1 and `reason`) and edges linking each tool to the skills it helps with. It does not expand search: a tool is offered with an answer by MCP's `suggested_tools`, and never changes which pages are searched. It is separate from `supports`, which means one concept grounds another.
- `catalog.py` keeps `weight` and `reason` on slim relationships so MCP can rank a tool's edges.
- `youspot` and `teal` are associated with their own domains (`youspot.com`, `tealhq.com`), so a question that names them reaches those pages. Indeed and the Foundation MCP have no domain.

## Version 1.15.6 changes

- Added the `researching_people` skill: learning about a specific person (what they post, what they have worked on, what you have in common) before reaching out or meeting them. Aliases and question phrases cover "research a person", "what someone is interested in", "learn about someone's work", and "find common ground".
- Linked it the way `referral` is linked: `researching_people` is part of `networking`; `networking` illustrates it and `week_4` illustrates it, so a match on the skill retrieves Networking and Week 4 pages (the YouSpot demo) through the existing `illustrates` expansion.
- Added `researching_people` to the `youspot.com` domain's associated concepts. Not added to The Muse or other third-party domains, so the Week 4 YouSpot material is the on-topic source for this question.

## Slim catalog route

- Added `GET /api/ontology/catalog` (`catalog.py`): the slim ontology that `mcp`, `chat` and `websearch` read to match questions, with an ETag. It drops relationship prose and the Mood Meter grid, which no matching code reads.

## Version 1.13.5 changes

- Normalized repeated relationship audit metadata into shared defaults, explicit overrides, and the existing needs-confirmation audit list. The API loader expands the metadata so relationship responses retain their existing shape.

## Version 1.13.4 changes

- Added four question-only phrases to the existing `explore` concept: researching roles and companies, researching companies, comparing employers, and learning what a job role is really like. They are not page-tagging aliases.
- Kept `illustrates` unchanged: when a query matches the object, search may retrieve the subject as its illustration. The relationship remains directional and is not generic relatedness.

## Version 1.2.0 changes

- Added canonical ontology classes for every concept referenced by domain records.
- Added Resume Resource, Career Development, Leadership, Growth Mindset, Grit,
  Purpose, Networking, Innovation, Motivation, Appreciation, and Week 1–Week 6.
- Added aliases and preferred terminology to support query-to-concept matching.
- Added ontology integrity tests ensuring every domain-associated concept maps
  to a canonical class ID.
- Preserved all existing domain search/crawl permissions. Crawl remains disabled
  for all domains pending review; the portal remains disabled for search and crawl.

## Version 1.3.0 changes

- Enabled `crawl_enabled` for all 13 remaining domain records.
- Removed `portal.sujeeth.org` from the ontology domain registry.
- Removed the `notes` field from every domain record.
- Preserved the existing `search_enabled` values and per-domain crawl policies.
- Confirmed that every domain-associated concept references a defined ontology class.

**Operational caution:** Enabling crawl permission in ontology authorizes the crawler to attempt these domains. It does not itself start a crawl. The crawler must still respect each site's robots.txt, terms, rate limits, and technical safeguards. Review the domain policies before running a full refresh.

## Version 1.3.1 changes

- Added aliases to the `donation` class (donate, donates, donated, donating, donations, gofundme, make a gift, monthly gift), so queries and page text using those words map to it.
- Replaced display names in `sujeeth.org` and `topics.sujeeth.org` `associated_concepts` with class IDs: `student`, `career_mentor`, `donor`, `donation`, `resource`, and `session`. Before this, those concepts were ignored, so content could not be tagged with them and queries about them found no domain.
- Removed "weekly meetings" from both domains. No class has that name, so it was already ignored. Add a class first if you want it back.

## Version 1.3.2 changes

- Removed `max_pages` from every domain's `crawl_policy`. Page limits are now set only in the websearch app.

## Version 1.3.3 changes

- Removed `refresh_interval_days` from every `crawl_policy`. Nothing read it. Crawl timing is set by the schedules in the websearch app.
- `crawl_policy` now holds `mode` and `respect_robots_txt`.

## Version 1.3.4 changes

- Added `crawl_policy.exclude_paths` for `tealhq.com`: `/job` and `/jobs`. TealHQ's job listings were about 78% of the indexed pages and are not relevant to students. The websearch app skips these paths when crawling and can purge what was already stored (`POST /api/index/purge-preview`, then `POST /api/index/purge`).

## Version 1.3.5 changes

- Extended `tealhq.com`'s `exclude_paths` to `/job`, `/jobs`, `/cv-examples`, and `/resume-synonyms`. A count of stored chunks showed job and jobs pages at about 45,000 chunks, CV examples at about 4,500, and resume synonym lists at about 5,500, out of 113,000 for the site.

## Version 1.3.6 changes

- Replaced `danielpink.substack.com` with `amycedmondson.com`, linked to `growth_mindset`, `leadership`, and `week_6`. The Substack site's `robots.txt` refused the crawler, so its job finished with one page skipped as `robots_denied` and nothing stored.

## Version 1.3.7 changes

- Tightened the index to fit its size limits (the 300 MB vector quota and 1 GB storage quota of the search service). A count of stored chunks showed 76,841, with `tealhq.com` at 57,680.
- `tealhq.com` now also excludes `/resume-examples` and `/cover-letter-examples` (about 17,200 chunks of near-duplicate per-job-title examples), `/resume-template`, `/resume-templates`, `/job-categories`, `/tool` (about 800), and `/career-paths/*-certifications` (6,838 chunks of per-role certification guides). Interview-question and career-guide pages under `/career-paths`, and `/post`, are kept.
- `mike-robbins.com` excludes `/tag`, `/category`, and `/linked_podcast_category`, which are archive pages that repeat post excerpts (about 800 chunks).

**After deploying an ontology change:** restart the websearch app (it caches the ontology in memory). If `exclude_paths` changed, run the websearch purge to remove what was stored before. If aliases or domain concepts changed, run the websearch re-tag (`POST /api/index/retag-preview`, then `POST /api/index/retag`) so existing chunks pick up the new tags.

## Version 1.5.7 changes

- Changed medicine.yale.edu's include_paths from /childstudy/news-article/ to /childstudy/ so the crawler can visit the Child Study section and discover its news article pages.

## Version 1.4.2 changes

- Connected `spotlight` and `career_development`. Added the relationship `spotlight_illustrates_career_development` (N:N) and added `career_development` to the `sujeeth.org` domain's `associated_concepts`, so career questions search Spotlight stories on sujeeth.org. Domain resolution reads only `associated_concepts`; the relationship documents the link and appears in the concept-relationship endpoints.
- Added the aliases `sales career`, `sales jobs`, `get a job in sales`, and `entry-level sales` to `career_development`.

**After deploying:** restart the websearch app (it caches the ontology in memory). If the search service stores aliases, reindex them.

## Version 1.10.0 changes

- Added an optional `index_policy` to a domain record: `{"text_in_memory": false}` keeps that domain's chunk text in the websearch table instead of in each instance's memory. The domain is still searched by keywords and vectors, and the text of the few chunks a search returns is read from the table. Absent means true. `/api/ontology/search-manifest` carries it with the rest of the record, and websearch applies a change on its next index check: the ontology answer is cached for `ONTOLOGY_CACHE_SECONDS` (2 minutes), and an instance reloads at most once per `LOCAL_INDEX_MIN_RELOAD_SECONDS` (10 minutes).
- Set it to false for `www.themuse.com` (40,344 chunks) and `medicine.yale.edu` (22,824 chunks), about 73% of the index. A chunk without text in memory gets no phrase-match bonus in ranking.

## Version 1.11.0 changes

- Spotlight stories now surface on the career skills they show, not only on career development. Added the `illustrates` relationships `spotlight_illustrates_networking`, `spotlight_illustrates_interviewing`, `spotlight_illustrates_job_application_strategy`, `spotlight_illustrates_salary_negotiation`, `spotlight_illustrates_volunteer` and `spotlight_illustrates_career_mentor` (N:N). A question that matches one of these concepts (including questions about volunteering and mentoring) now also searches Spotlight, and the websearch app reserves its Spotlight places for the question. No domain change was needed: `sujeeth.org` already lists `spotlight` in its `associated_concepts`, and domain resolution reads only that list.

**After deploying:** restart the websearch app (it caches the ontology in memory).

## Version 1.12.0 changes

- Added the `referral` class (category `skill`, audiences student and mentor): asking someone you know to recommend or introduce you. Aliases are phrases such as `ask for a referral`, `get a referral`, `referral from a mentor`, `warm introduction`; none is a bare common word.
- Tied it to networking: `referral_is_part_of_networking` (`is_part_of`), and two `illustrates` relationships, `networking_illustrates_referral` and `week_4_illustrates_referral`, so a referral question also searches pages tagged Networking or Week 4 without waiting for a reindex.
- Added `referral` to the student's current and past stages, to the skills in `source_precedence`, and to the `associated_concepts` of `sujeeth.org`, `youspot.com` and `www.themuse.com`.

**After deploying:** restart the websearch app (it caches the ontology in memory). Pages are tagged `referral` when they are indexed, so reindex or recrawl `sujeeth.org` to tag existing pages that mention referrals directly.

## Version 1.12.1 changes

- Added `query_phrases` to `interviewing`: `interview`, `interviews`, `prepare for an interview`, `interview preparation`. Before, a plain question such as "how do I prepare for an interview" scored `networking` (via "informational interview") and `interviewing` (via "job interview") at the same weak 0.33, so the search asked "Are you asking about Networking or Interviewing?". `interviewing` now scores 1.4 and no question is asked. Query phrases never tag page content, so no new pages are tagged `interviewing`.
- A question that names an informational interview still matches both concepts outright (1.2 and 1.1) and searches both.

**After deploying:** restart the websearch app (it caches the ontology).
