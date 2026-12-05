"""Steps up Sonarr shows tagged "trial" (added by a Trakt list with only the
pilot monitored) as people watch them in Plex.

- Pilot and episodes 2-3 that Sonarr's automatic search didn't find within
  GRAB_AFTER_HOURS: grab the best single-episode release a manual search
  finds, which also covers the indexers set to manual search only.
- Pilot watched: monitor episodes 2-3 and search. If they still have no file
  FALLBACK_DAYS after the pilot was watched, monitor the whole first season
  (Brazilian dual-audio releases are often season packs only).
- Episodes 1-3 watched (or anything later): drop the trial tag, tag it
  "promoted", switch it to PROMOTED_PROFILE_ID (1080p) and monitor its first
  season and new seasons. Each time half of the latest monitored season is
  watched, the next season follows; the tag goes when all are monitored.
- Nothing downloaded FALLBACK_DAYS after being added: monitor the whole first
  season, if the trial budget allows it.
- More than MAX_TRIALS trial shows, or trial shows on disk or downloading
  past BUDGET_GB: the Trakt list with the
  trial tag stops adding shows and the fallback above is skipped, until
  Maintainerr's "Shows to try" group deletes ignored trials.

Ignored trials are deleted by Maintainerr, not here.
"""

import datetime
import json
import os
import urllib.request

SONARR = os.environ["SONARR_URL"].rstrip("/")
SONARR_KEY = os.environ["SONARR_API_KEY"]
PLEX = os.environ["PLEX_URL"].rstrip("/")
PLEX_TOKEN = os.environ["PLEX_TOKEN"]
PLEX_TV_SECTION = os.environ["PLEX_TV_SECTION"]
TRIAL_TAG = os.environ.get("TRIAL_TAG", "trial")
BUDGET_BYTES = int(float(os.environ["BUDGET_GB"]) * 1e9)
# A list that suddenly adds many shows is misconfigured: pause it.
MAX_TRIALS = int(os.environ["MAX_TRIALS"])
FALLBACK = datetime.timedelta(days=float(os.environ["FALLBACK_DAYS"]))
GRAB_AFTER = datetime.timedelta(hours=float(os.environ["GRAB_AFTER_HOURS"]))
PROMOTED_TAG = "promoted"
# Mislabeled releases (a whole season named as one episode) can be huge.
MAX_EPISODE_BYTES = int(float(os.environ["MAX_EPISODE_GB"]) * 1e9)
PROMOTED_PROFILE_ID = int(os.environ["PROMOTED_PROFILE_ID"])
DRY_RUN = os.environ.get("DRY_RUN", "") not in ("", "0", "false")
NOW = datetime.datetime.now(datetime.timezone.utc)


def http(method, url, headers, body=None, timeout=120):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


def sonarr(method, path, body=None, timeout=120):
    headers = {"X-Api-Key": SONARR_KEY, "Content-Type": "application/json"}
    return http(method, SONARR + "/api/v3" + path, headers, body, timeout)


def plex(path):
    sep = "&" if "?" in path else "?"
    headers = {"X-Plex-Token": PLEX_TOKEN, "Accept": "application/json"}
    return http("GET", f"{PLEX}{path}{sep}includeGuids=1", headers)["MediaContainer"]


def change(what, method, path, body=None):
    print(("[dry run] " if DRY_RUN else "") + what)
    if not DRY_RUN:
        sonarr(method, path, body)


def parse_time(value):
    return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))


def gb(n):
    return f"{n / 1e9:.0f} GB"


def plex_show_keys():
    """tvdb id -> Plex rating key for every show in the TV library."""
    by_tvdb = {}
    for show in plex(f"/library/sections/{PLEX_TV_SECTION}/all").get("Metadata", []):
        for guid in show.get("Guid", []):
            if guid["id"].startswith("tvdb://"):
                by_tvdb[int(guid["id"][7:])] = show["ratingKey"]
    return by_tvdb


def watched_episodes(rating_key):
    watched = {}
    for ep in plex(f"/library/metadata/{rating_key}/allLeaves").get("Metadata", []):
        if ep.get("viewCount", 0) > 0 and "parentIndex" in ep and "index" in ep:
            seen = ep.get("lastViewedAt")
            watched[(ep["parentIndex"], ep["index"])] = (
                datetime.datetime.fromtimestamp(seen, datetime.timezone.utc) if seen else NOW
            )
    return watched


def monitor_episodes(series, episodes, why):
    todo = [e for e in episodes if not e["monitored"]]
    if not todo:
        return False
    names = ", ".join(f"S{e['seasonNumber']:02}E{e['episodeNumber']:02}" for e in todo)
    change(f"{series['title']}: monitor {names} ({why})", "PUT", "/episode/monitor",
           {"episodeIds": [e["id"] for e in todo], "monitored": True})
    return True


def monitor_season(series, season_number, episodes, why):
    season_eps = [e for e in episodes if e["seasonNumber"] == season_number]
    if not monitor_episodes(series, season_eps, why):
        return
    for s in series["seasons"]:
        if s["seasonNumber"] == season_number:
            s["monitored"] = True
    change(f"{series['title']}: monitor season {season_number}", "PUT", f"/series/{series['id']}", series)
    change(f"{series['title']}: search season {season_number}", "POST", "/command",
           {"name": "SeasonSearch", "seriesId": series["id"], "seasonNumber": season_number})


def grab_single(series, episode):
    """Grab the release Sonarr ranks best for one episode, from any indexer.
    Season packs are left out: that's what the season fallback is for."""
    name = f"{series['title']} S{episode['seasonNumber']:02}E{episode['episodeNumber']:02}"
    # A manual search asks every indexer and can take minutes.
    releases = [r for r in sonarr("GET", f"/release?episodeId={episode['id']}", timeout=300)
                if r.get("approved") and not r.get("fullSeason")
                and r.get("size", 0) <= MAX_EPISODE_BYTES]
    if not releases:
        print(f"{name}: no single-episode release up to {gb(MAX_EPISODE_BYTES)} found")
        return False
    best = releases[0]
    change(f"{name}: grab {best['title']} ({gb(best.get('size', 0))}, {best.get('indexer')})",
           "POST", "/release", {"guid": best["guid"], "indexerId": best["indexerId"]})
    return True


def promote(series, episodes, trial_tag_id, promoted_tag_id):
    """Watched: keep the show, but only its first season (in the promoted
    quality profile) and new seasons. Later seasons follow one at a time."""
    first_season = episodes[0]["seasonNumber"]
    series["monitored"] = True
    series["monitorNewItems"] = "all"
    series["qualityProfileId"] = PROMOTED_PROFILE_ID
    series["tags"] = [t for t in series["tags"] if t != trial_tag_id] + [promoted_tag_id]
    change(f"{series['title']}: watched, promoted (trial tag removed, quality profile {PROMOTED_PROFILE_ID})",
           "PUT", f"/series/{series['id']}", series)
    monitor_season(series, first_season, episodes, "promoted")


def next_season(series, episodes, watched, promoted_tag_id):
    """Promoted show: once half of the latest monitored season is watched,
    monitor and search the next one. Drop the tag when none are left."""
    seasons = sorted({e["seasonNumber"] for e in episodes})
    monitored = [n for n in seasons if any(e["monitored"] for e in episodes if e["seasonNumber"] == n)]
    current = max(monitored) if monitored else seasons[0]
    later = [n for n in seasons if n > current]
    if not later:
        series["tags"] = [t for t in series["tags"] if t != promoted_tag_id]
        change(f"{series['title']}: every season monitored, promoted tag removed",
               "PUT", f"/series/{series['id']}", series)
        return
    current_eps = [e for e in episodes if e["seasonNumber"] == current]
    seen = sum((e["seasonNumber"], e["episodeNumber"]) in watched for e in current_eps)
    if seen * 2 >= len(current_eps):
        monitor_season(series, later[0], episodes, f"{seen}/{len(current_eps)} of season {current} watched")


def main():
    tags = {t["label"]: t["id"] for t in sonarr("GET", "/tag")}
    if TRIAL_TAG not in tags:
        print(f"no '{TRIAL_TAG}' tag in Sonarr, nothing to do")
        return
    trial_tag_id = tags[TRIAL_TAG]
    if PROMOTED_TAG not in tags:
        print(f"creating '{PROMOTED_TAG}' tag")
        tags[PROMOTED_TAG] = -1 if DRY_RUN else sonarr("POST", "/tag", {"label": PROMOTED_TAG})["id"]
    promoted_tag_id = tags[PROMOTED_TAG]
    all_series = sonarr("GET", "/series")
    trials = [s for s in all_series if trial_tag_id in s["tags"]]
    promoted = [s for s in all_series if promoted_tag_id in s["tags"]]

    queue = sonarr("GET", "/queue?pageSize=1000&includeUnknownSeriesItems=false")["records"]
    # A season pack shows up once per episode, each with the pack's full size.
    queued_size, queued_eps, counted = {}, set(), set()
    for item in queue:
        download = item.get("downloadId") or item["id"]
        if download not in counted:
            counted.add(download)
            queued_size[item.get("seriesId")] = queued_size.get(item.get("seriesId"), 0) + item.get("size", 0)
        if item.get("episodeId"):
            queued_eps.add(item["episodeId"])

    used = sum((s.get("statistics") or {}).get("sizeOnDisk", 0) + queued_size.get(s["id"], 0) for s in trials)
    too_many = len(trials) > MAX_TRIALS
    over_budget = used > BUDGET_BYTES or too_many
    print(f"{len(trials)} trial show(s) (max {MAX_TRIALS}), {gb(used)} of {gb(BUDGET_BYTES)} budget"
          + (" - too many trials" if too_many else "") + (" - over budget" if used > BUDGET_BYTES else ""))

    plex_keys = plex_show_keys() if trials or promoted else {}

    def load(series):
        episodes = sorted(
            (e for e in sonarr("GET", f"/episode?seriesId={series['id']}") if e["seasonNumber"] > 0),
            key=lambda e: (e["seasonNumber"], e["episodeNumber"]),
        )
        key = plex_keys.get(series.get("tvdbId"))
        return episodes, (watched_episodes(key) if key else {})

    for series in promoted:
        try:
            episodes, watched = load(series)
            if episodes:
                next_season(series, episodes, watched, promoted_tag_id)
        except Exception as err:  # one show failing shouldn't stop the rest
            print(f"{series['title']}: failed: {err}")

    for series in trials:
      try:
        episodes, watched = load(series)
        if not episodes:
            continue
        first3 = episodes[:3]
        is_watched = lambda e: (e["seasonNumber"], e["episodeNumber"]) in watched
        later_watched = any(is_watched(e) for e in episodes[3:])
        has_file_or_queued = lambda e: e["hasFile"] or e["id"] in queued_eps

        if later_watched or all(is_watched(e) for e in first3):
            promote(series, episodes, trial_tag_id, promoted_tag_id)
            continue

        # Sonarr's automatic search only uses some indexers, and the usual ones
        # rarely carry single episodes. Grab the best single-episode release a
        # manual search finds (all indexers), once the automatic search had its turn.
        if NOW - parse_time(series["added"]) > GRAB_AFTER:
            pilot_watched = is_watched(first3[0])
            for e in first3:
                if e["monitored"] and not has_file_or_queued(e):
                    if over_budget and not pilot_watched:
                        print(f"{series['title']}: pilot grab skipped (over budget)")
                        break
                    if grab_single(series, e):
                        queued_eps.add(e["id"])

        if is_watched(first3[0]):
            next_two = first3[1:]
            if monitor_episodes(series, next_two, "pilot watched"):
                change(f"{series['title']}: search episodes 2-3", "POST", "/command",
                       {"name": "EpisodeSearch", "episodeIds": [e["id"] for e in next_two]})
            elif (not all(has_file_or_queued(e) for e in next_two)
                  and NOW - watched[(first3[0]["seasonNumber"], first3[0]["episodeNumber"])] > FALLBACK):
                monitor_season(series, first3[0]["seasonNumber"], episodes, "episodes 2-3 not found")
        elif not any(has_file_or_queued(e) for e in episodes):
            if NOW - parse_time(series["added"]) < FALLBACK:
                continue
            if over_budget:
                print(f"{series['title']}: no pilot found, season fallback skipped (over budget)")
                continue
            monitor_season(series, first3[0]["seasonNumber"], episodes, "no single-episode release found")
      except Exception as err:  # one show failing shouldn't stop the rest
        print(f"{series['title']}: failed: {err}")

    for lst in sonarr("GET", "/importlist"):
        if trial_tag_id in lst.get("tags", []) and lst["enableAutomaticAdd"] == over_budget:
            lst["enableAutomaticAdd"] = not over_budget
            state = "resumed" if not over_budget else "paused (over budget)"
            change(f"list '{lst['name']}': {state}", "PUT", f"/importlist/{lst['id']}?forceSave=true", lst)


if __name__ == "__main__":
    main()
