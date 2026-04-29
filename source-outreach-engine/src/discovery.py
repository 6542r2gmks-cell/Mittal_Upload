from __future__ import annotations

import csv
import json
import logging
import sqlite3
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import urlparse
from bs4 import BeautifulSoup
from .llm import generate_text, generate_text_with_metadata
from .db import log_ai_call, outreach_conflict_status

from .discovery_browser import browser_available, browser_fetch_url
from .discovery_sources import discovery_sources, get_curated_sources, manual_seed_source
from .enrichment import enrich_contact
from .normalize import extract_domain, normalize_email_literal, normalize_organization
from .scraping import (
    base_domain,
    email_specificity_score,
    extract_contact_points,
    extract_page_date,
    extract_page_organization,
    extract_social_platforms,
    fetch_url_with_fallback,
    find_contact_pages,
    is_allowed_url,
    page_has_contact_context,
    page_looks_blocked,
    page_has_protected_email_signal,
    search_keyword,
)
from .utils import compact_whitespace, utc_now_iso, write_csv

LOGGER = logging.getLogger(__name__)
DISCOVERY_EXPORT_SYNC_NAME = "discovery_csv_exports_fingerprint"

DISCOVERY_EXPORT_FILES = (
    "discovery_priority_targets.csv",
    "discovery_manual_extract.csv",
    "discovery_creator_reels_shortlist.csv",
    "discovery_short_form_creator_orgs.csv",
    "discovery_short_form_creator_targets.csv",
    "discovery_shortlist.csv",
)

SOURCE_TYPE_TO_CATEGORY = {
    "museums": "museum",
    "publications": "magazine",
    "influencers": "influencer",
    "educators": "education",
    "advocacy": "advocacy",
    "government": "government",
}

ACTIVE_DISCOVERY_STATES = {
    "pending",
    "researching",
    "shortlist",
    "retry_later",
    "ready_to_promote",
    "reviewed_keep",
}
AUTO_REVIEW_DISCOVERY_STATES = {
    "pending",
    "researching",
    "retry_later",
    "reviewed_keep",
}
_UNSET = object()

DISCOVERY_DAILY_SYNC_NAME = "discovery_daily_refill"
DISCOVERY_LLM_BUDGET_PREFIX = "discovery_llm_budget"
DAILY_REFILL_SOURCE_FILES = (
    ("educators", "Manual Curriculum Distribution Refresh", "manual_curriculum_distribution_refresh.txt"),
    ("educators", "Manual Homeschool Curriculum Refresh", "manual_homeschool_curriculum_refresh.txt"),
    ("educators", "Manual District Curriculum Refresh", "manual_district_curriculum_refresh.txt"),
    ("educators", "Manual University Outreach Refresh", "manual_university_outreach_refresh.txt"),
    ("educators", "Manual STEM Programs Refresh", "manual_stem_programs_refresh.txt"),
    ("educators", "Manual Second Order Channels Refresh", "manual_second_order_channels_refresh.txt"),
    ("influencers", "Manual Niche STEM Creators Refresh", "manual_niche_stem_creators_refresh.txt"),
    ("educators", "Manual Topoff Refresh", "manual_topoff_refresh.txt"),
)

SOURCE_TYPE_TO_SUBCATEGORY = {
    "museums": "science_museum",
    "publications": "oil_gas_publication",
    "influencers": "stem_influencer",
    "educators": "education",
    "advocacy": "oil_gas_advocacy",
    "government": "government_energy",
}

ORGANIZATION_OVERRIDES = {
    "jpt.spe.org": "Journal of Petroleum Technology",
    "www.worldoil.com": "World Oil",
    "www.azscience.org": "Arizona Science Center",
    "azscience.org": "Arizona Science Center",
    "www.fortworthmuseum.org": "Fort Worth Museum of Science and History",
    "www.fwmuseum.org": "Fort Worth Museum of Science and History",
    "lawrencehallofscience.org": "Lawrence Hall of Science",
    "www.lawrencehallofscience.org": "Lawrence Hall of Science",
    "www.omsi.edu": "Oregon Museum of Science and Industry",
    "www.sciencemuseumok.org": "Science Museum Oklahoma",
    "www.bricksmuseum.org": "BRICKS Museum",
    "www.museumofdiscovery.org": "Museum of Discovery",
    "mods.org": "Museum of Discovery and Science",
    "visitmosac.org": "Museum of Science and Curiosity",
    "greatscience.com": "Great Lakes Science Center",
    "www.discoverycube.org": "Discovery Cube",
    "discoverycube.org": "Discovery Cube",
    "www.kohlchildrensmuseum.org": "Kohl Children's Museum",
    "kcmgc.org": "Kohl Children's Museum",
    "thebakken.org": "The Bakken Museum",
    "chabotspace.org": "Chabot Space and Science Center",
    "www.lsc.org": "Liberty Science Center",
    "lsc.org": "Liberty Science Center",
    "www.sciowa.org": "Science Center of Iowa",
    "sciowa.org": "Science Center of Iowa",
    "www.adventuresci.org": "Adventure Science Center",
    "adventuresci.org": "Adventure Science Center",
    "fi.edu": "The Franklin Institute",
    "www.fi.edu": "The Franklin Institute",
    "www.calacademy.org": "California Academy of Sciences",
    "www.tcmuseum.org": "Tellus Science Museum",
    "www.sciencefriday.com": "Science Friday",
    "www.kidsdiscover.com": "Kids Discover",
    "www.brainchildmag.com": "Brainchild Magazine",
    "www.naturalgasintel.com": "Natural Gas Intelligence",
    "naturalgasintel.com": "Natural Gas Intelligence",
    "www.hydrocarbonprocessing.com": "Hydrocarbon Processing",
    "hydrocarbonprocessing.com": "Hydrocarbon Processing",
    "www.aogr.com": "American Oil & Gas Reporter",
    "aogr.com": "American Oil & Gas Reporter",
    "stemgrants.com": "STEM Grants",
    "www.stemgrants.com": "STEM Grants",
    "juskidsacademy.com": "JUSKids Academy",
    "www.juskidsacademy.com": "JUSKids Academy",
    "robodojostemacademy.org": "RoboDojo STEM Academy",
    "www.robodojostemacademy.org": "RoboDojo STEM Academy",
    "iheartstem.org": "I Heart STEM",
    "www.iheartstem.org": "I Heart STEM",
    "kidsstemstudio.com": "Kids Stem Studio",
    "www.kidsstemstudio.com": "Kids Stem Studio",
    "steme.org": "STEM·E",
    "www.steme.org": "STEM·E",
    "youngengineers.org": "Young Engineers",
    "www.youngengineers.org": "Young Engineers",
    "stemkids.help": "STEM KIDS",
    "www.stemkids.help": "STEM KIDS",
    "stemforallacademy.org": "STEM For All Academy",
    "www.stemforallacademy.org": "STEM For All Academy",
    "stemischildsplay.com": "STEM Is Child's Play",
    "www.stemischildsplay.com": "STEM Is Child's Play",
    "stemandroboticscenter.com": "STEM and Robotics Center",
    "www.stemandroboticscenter.com": "STEM and Robotics Center",
    "independenthomeschool.com": "Independent Homeschool",
    "www.independenthomeschool.com": "Independent Homeschool",
    "www.teachengineering.org": "TeachEngineering",
    "teachengineering.org": "TeachEngineering",
    "www.tynker.com": "Tynker",
    "tynker.com": "Tynker",
    "www.snexplores.org": "Science News Explores",
    "snexplores.org": "Science News Explores",
    "www.sciencenews.org": "Science News Explores",
    "sciencenews.org": "Science News Explores",
    "www.ipaa.org": "Independent Petroleum Association of America",
    "ipaa.org": "Independent Petroleum Association of America",
    "www.energyworkforce.org": "Energy Workforce & Technology Council",
    "energyworkforce.org": "Energy Workforce & Technology Council",
    "www.ndoil.org": "North Dakota Petroleum Council",
    "ndoil.org": "North Dakota Petroleum Council",
    "www.usoga.org": "US Oil & Gas Association",
    "usoga.org": "US Oil & Gas Association",
    "www.kioga.org": "Kansas Independent Oil & Gas Association",
    "kioga.org": "Kansas Independent Oil & Gas Association",
    "www.ipanm.org": "Independent Petroleum Association of New Mexico",
    "ipanm.org": "Independent Petroleum Association of New Mexico",
    "www.aoga.org": "Alaska Oil and Gas Association",
    "aoga.org": "Alaska Oil and Gas Association",
    "www.txoga.org": "Texas Oil & Gas Association",
    "txoga.org": "Texas Oil & Gas Association",
    "www.lmoga.com": "Louisiana Mid-Continent Oil & Gas Association",
    "lmoga.com": "Louisiana Mid-Continent Oil & Gas Association",
    "www.okoga.com": "Oklahoma Oil & Gas Association",
    "okoga.com": "Oklahoma Oil & Gas Association",
    "www.texasalliance.org": "Texas Alliance of Energy Producers",
    "texasalliance.org": "Texas Alliance of Energy Producers",
    "www.nmoga.org": "New Mexico Oil & Gas Association",
    "nmoga.org": "New Mexico Oil & Gas Association",
    "pawyo.org": "Petroleum Association of Wyoming",
    "www.pawyo.org": "Petroleum Association of Wyoming",
    "www.eia.gov": "U.S. Energy Information Administration",
    "eia.gov": "U.S. Energy Information Administration",
    "www.nasa.gov": "NASA STEM Engagement",
    "nasa.gov": "NASA STEM Engagement",
    "www.emnrd.nm.gov": "New Mexico Oil Conservation Division",
    "emnrd.nm.gov": "New Mexico Oil Conservation Division",
    "dep.wv.gov": "West Virginia Office of Oil and Gas",
    "www.dmr.nd.gov": "North Dakota Department of Mineral Resources",
    "dmr.nd.gov": "North Dakota Department of Mineral Resources",
    "oilandgas.ohiodnr.gov": "Ohio Division of Oil & Gas Resources",
    "oklahoma.gov": "Oklahoma Corporation Commission",
    "www.kcc.ks.gov": "Kansas Corporation Commission Oil & Gas",
    "kcc.ks.gov": "Kansas Corporation Commission Oil & Gas",
    "www.need.org": "National Energy Education Development Project",
    "need.org": "National Energy Education Development Project",
    "www.teachhub.com": "TeachHUB",
    "teachhub.com": "TeachHUB",
    "www.generationgenius.com": "Generation Genius",
    "generationgenius.com": "Generation Genius",
    "littlebinsforlittlehands.com": "Little Bins for Little Hands",
    "www.littlebinsforlittlehands.com": "Little Bins for Little Hands",
    "www.notimeforflashcards.com": "No Time For Flash Cards",
    "notimeforflashcards.com": "No Time For Flash Cards",
    "www.kitchencounterchronicle.com": "Kitchen Counter Chronicles",
    "kitchencounterchronicle.com": "Kitchen Counter Chronicles",
    "www.seattleschild.com": "Seattle's Child",
    "seattleschild.com": "Seattle's Child",
    "successfulstemeducation.org": "Successful STEM Education",
    "www.successfulstemeducation.org": "Successful STEM Education",
    "stemeducationnetwork.org": "STEM Education Network",
    "www.stemeducationnetwork.org": "STEM Education Network",
    "steamacademies.org": "STEAM Academies",
    "www.steamacademies.org": "STEAM Academies",
    "cstem.org": "C-STEM",
    "www.cstem.org": "C-STEM",
    "stemed.org": "STEM-ED",
    "www.stemed.org": "STEM-ED",
    "tcstem.org": "Teach Children STEM",
    "www.tcstem.org": "Teach Children STEM",
    "science-kids.org": "Science Kids",
    "www.science-kids.org": "Science Kids",
    "science-sparks.com": "Science Sparks",
    "www.science-sparks.com": "Science Sparks",
    "buggyandbuddy.com": "Buggy and Buddy",
    "www.buggyandbuddy.com": "Buggy and Buddy",
    "thehomeschoolscientist.com": "The Homeschool Scientist",
    "www.thehomeschoolscientist.com": "The Homeschool Scientist",
    "babbledabbledo.com": "Babble Dabble Do",
    "www.babbledabbledo.com": "Babble Dabble Do",
    "handsonaswegrow.com": "Hands On As We Grow",
    "www.handsonaswegrow.com": "Hands On As We Grow",
    "mombrite.com": "Mombrite",
    "www.mombrite.com": "Mombrite",
    "preschoolsteam.com": "Preschool STEAM",
    "www.preschoolsteam.com": "Preschool STEAM",
    "sciencekiddo.com": "The Science Kiddo",
    "www.sciencekiddo.com": "The Science Kiddo",
    "wspa.org": "Western States Petroleum Association",
    "www.wspa.org": "Western States Petroleum Association",
    "consumerenergyalliance.org": "Consumer Energy Alliance",
    "www.consumerenergyalliance.org": "Consumer Energy Alliance",
    "axpc.org": "American Exploration & Production Council",
    "www.axpc.org": "American Exploration & Production Council",
    "noia.org": "National Ocean Industries Association",
    "www.noia.org": "National Ocean Industries Association",
    "boem.gov": "Bureau of Ocean Energy Management",
    "www.boem.gov": "Bureau of Ocean Energy Management",
    "blm.gov": "Bureau of Land Management",
    "www.blm.gov": "Bureau of Land Management",
    "howweelearn.com": "How Wee Learn",
    "www.howweelearn.com": "How Wee Learn",
    "123homeschool4me.com": "123 Homeschool 4 Me",
    "www.123homeschool4me.com": "123 Homeschool 4 Me",
    "funlearningforkids.com": "Fun Learning for Kids",
    "www.funlearningforkids.com": "Fun Learning for Kids",
    "shop.funlearningforkids.com": "Fun Learning for Kids",
    "leftbraincraftbrain.com": "Left Brain Craft Brain",
    "www.leftbraincraftbrain.com": "Left Brain Craft Brain",
    "team-cartwright.com": "Team Cartwright",
    "www.team-cartwright.com": "Team Cartwright",
    "stemteachersclub.com": "STEM Teachers Club",
    "www.stemteachersclub.com": "STEM Teachers Club",
    "kiddiescience.org": "Kiddie Science",
    "www.kiddiescience.org": "Kiddie Science",
    "stemactivitiesforkids.com": "STEM Activities for Kids",
    "www.stemactivitiesforkids.com": "STEM Activities for Kids",
    "steamosaurus.com": "STEAMsational",
    "www.steamosaurus.com": "STEAMsational",
    "scienceshowforkids.com": "Science Show for Kids",
    "www.scienceshowforkids.com": "Science Show for Kids",
    "stemday4kids.org": "STEM Day",
    "www.stemday4kids.org": "STEM Day",
    "sciencefun.org": "Science Fun",
    "www.sciencefun.org": "Science Fun",
    "steampoweredfamily.com": "STEAM Powered Family",
    "www.steampoweredfamily.com": "STEAM Powered Family",
    "mysteryscience.com": "Mystery Science",
    "www.mysteryscience.com": "Mystery Science",
    "teachstemglobal.org": "Teach STEM Global",
    "www.teachstemglobal.org": "Teach STEM Global",
    "edu.creatorcamp.org": "Creator Camp",
    "creatorcamp.org": "Creator Camp",
    "www.creatorcamp.org": "Creator Camp",
    "stemforkids.info": "STEM For Kids",
    "www.stemforkids.info": "STEM For Kids",
    "www.learninga-z.com": "Learning A-Z",
    "learninga-z.com": "Learning A-Z",
    "www.commonlit.org": "CommonLit",
    "commonlit.org": "CommonLit",
    "www.ngsa.org": "Natural Gas Supply Association",
    "ngsa.org": "Natural Gas Supply Association",
    "www.simplek12.com": "SimpleK12",
    "simplek12.com": "SimpleK12",
    "www.learning.com": "Learning.com",
    "learning.com": "Learning.com",
    "www.projecttomorrow.org": "Project Tomorrow",
    "projecttomorrow.org": "Project Tomorrow",
    "www.api.org": "American Petroleum Institute",
    "api.org": "American Petroleum Institute",
    "www.nagc.org": "National Association for Gifted Children",
    "nagc.org": "National Association for Gifted Children",
    "www.naf.org": "NAF",
    "naf.org": "NAF",
    "www.energyindepth.org": "Energy In Depth",
    "energyindepth.org": "Energy In Depth",
    "www.classwallet.com": "ClassWallet",
    "classwallet.com": "ClassWallet",
    "www.youcubed.org": "YouCubed",
    "youcubed.org": "YouCubed",
    "nau.edu": "Northern Arizona University STEM Education",
    "www.nau.edu": "Northern Arizona University STEM Education",
    "stem.northeastern.edu": "Northeastern STEM Education",
    "steminstitute.org": "STEM Institute",
    "www.steminstitute.org": "STEM Institute",
    "coga.org": "Colorado Oil & Gas Association",
    "www.coga.org": "Colorado Oil & Gas Association",
    "indianaoga.org": "Indiana Oil and Gas Association",
    "www.indianaoga.org": "Indiana Oil and Gas Association",
    "vaoilandgas.com": "Virginia Oil and Gas Association",
    "www.vaoilandgas.com": "Virginia Oil and Gas Association",
    "westernenergyalliance.org": "Western Energy Alliance",
    "www.westernenergyalliance.org": "Western Energy Alliance",
    "usea.org": "United States Energy Association",
    "www.usea.org": "United States Energy Association",
    "ogwausa.com": "Oilfield Workers and Advocates",
    "www.ogwausa.com": "Oilfield Workers and Advocates",
    "naro-us.org": "National Association of Royalty Owners",
    "www.naro-us.org": "National Association of Royalty Owners",
    "rrc.texas.gov": "Texas Railroad Commission Oil & Gas",
    "www.rrc.texas.gov": "Texas Railroad Commission Oil & Gas",
    "energy.ca.gov": "California Energy Commission",
    "www.energy.ca.gov": "California Energy Commission",
    "ecmc.state.co.us": "Colorado Energy and Carbon Management Commission",
    "dnr.mo.gov": "Missouri Department of Natural Resources Oil & Gas",
    "www.dnr.mo.gov": "Missouri Department of Natural Resources Oil & Gas",
    "ogcc.idaho.gov": "Idaho Oil and Gas Conservation Commission",
}


def list_discovery_sources() -> list[dict[str, str]]:
    return discovery_sources()


def sync_discovery_csv_exports(conn: sqlite3.Connection, config) -> int:
    imported = 0
    for filename in DISCOVERY_EXPORT_FILES:
        path = config.data_dir / filename
        if not path.exists():
            continue
        imported += _import_discovery_csv(conn, path)
    conn.commit()
    return imported


def _discovery_export_fingerprint(config) -> str:
    parts: list[str] = []
    for filename in DISCOVERY_EXPORT_FILES:
        path = config.data_dir / filename
        if not path.exists():
            continue
        stat = path.stat()
        parts.append(f"{filename}:{stat.st_mtime_ns}:{stat.st_size}")
    return "|".join(parts)


def sync_discovery_csv_exports_if_changed(conn: sqlite3.Connection, config) -> int:
    fingerprint = _discovery_export_fingerprint(config)
    row = conn.execute(
        "SELECT last_uid FROM sync_state WHERE sync_name = ?",
        (DISCOVERY_EXPORT_SYNC_NAME,),
    ).fetchone()
    if row and (row["last_uid"] or "") == fingerprint:
        return 0
    imported = sync_discovery_csv_exports(conn, config)
    conn.execute(
        """
        INSERT INTO sync_state (sync_name, last_uid, last_run_at)
        VALUES (?, ?, ?)
        ON CONFLICT(sync_name) DO UPDATE SET last_uid = excluded.last_uid, last_run_at = excluded.last_run_at
        """,
        (DISCOVERY_EXPORT_SYNC_NAME, fingerprint, utc_now_iso()),
    )
    conn.commit()
    return imported


def insert_discovery_run(conn: sqlite3.Connection, keyword: str) -> int:
    cursor = conn.execute(
        "INSERT INTO discovery_runs (keyword, started_at, status, result_count, notes) VALUES (?, ?, ?, ?, ?)",
        (keyword, utc_now_iso(), "running", 0, ""),
    )
    conn.commit()
    return int(cursor.lastrowid)


def _ensure_csv_import_run(conn: sqlite3.Connection, path: Path, source_type: str) -> int:
    keyword = f"CSV Import: {path.name}"
    row = conn.execute(
        "SELECT id FROM discovery_runs WHERE keyword = ? ORDER BY id DESC LIMIT 1",
        (keyword,),
    ).fetchone()
    notes = json.dumps(
        {
            "source_type": source_type,
            "source_name": path.stem.replace("_", " ").title(),
            "seed_urls": 0,
            "sites_considered": 0,
            "pages_fetched": 0,
            "browser_fetches": 0,
            "contact_pages_fetched": 0,
            "candidates_seen": 0,
            "accepted_rows": 0,
            "inserted_rows": 0,
            "review_candidate_rows": 0,
            "discarded_rows": 0,
            "rejected_reasons": {},
            "accepted_samples": [],
            "csv_import": True,
            "csv_path": str(path),
        },
        ensure_ascii=False,
    )
    if row:
        conn.execute(
            """
            UPDATE discovery_runs
            SET started_at = ?, completed_at = ?, status = 'completed', result_count = 0, notes = ?
            WHERE id = ?
            """,
            (utc_now_iso(), utc_now_iso(), notes, int(row["id"])),
        )
        return int(row["id"])
    cursor = conn.execute(
        """
        INSERT INTO discovery_runs (keyword, started_at, completed_at, status, result_count, notes)
        VALUES (?, ?, ?, 'completed', 0, ?)
        """,
        (keyword, utc_now_iso(), utc_now_iso(), notes),
    )
    return int(cursor.lastrowid)


def _load_csv_export_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(line for line in handle if line.strip())
        return [dict(row) for row in reader]


def _csv_source_type(row: dict[str, str], path: Path) -> str:
    source_type = (row.get("source_type") or "").strip().lower()
    if source_type:
        return source_type
    stem = path.stem.lower()
    if "creator" in stem or "influencer" in stem:
        return "influencers"
    if "manual_extract" in stem:
        return "educators"
    return "educators"


def _import_discovery_csv(conn: sqlite3.Connection, path: Path) -> int:
    rows = _load_csv_export_rows(path)
    imported = 0
    runs: dict[str, int] = {}
    for row in rows:
        website_url = (row.get("website_url") or row.get("source_url") or "").strip()
        if not website_url:
            continue
        source_type = _csv_source_type(row, path)
        if source_type not in runs:
            runs[source_type] = _ensure_csv_import_run(conn, path, source_type)
        best_email = normalize_email_literal(row.get("best_email") or row.get("email") or "")
        source_url = (row.get("source_url") or website_url).strip()
        domain = (row.get("domain") or base_domain(website_url) or extract_domain(best_email)).strip().lower()
        organization = (row.get("organization") or "").strip()
        contact_name = (row.get("best_contact_name") or row.get("contact_name") or "").strip()
        state = ((row.get("state") or "").strip().lower() or ("researching" if not best_email else "pending"))
        decision_reason = (
            (row.get("decision_reason") or "").strip()
            or ("manual extraction needed from export backlog" if not best_email else "Imported from discovery export")
        )
        evidence_bits = [
            (row.get("evidence_snippet") or "").strip(),
            (row.get("contacts") or "").strip(),
            (row.get("emails") or row.get("all_emails") or "").strip(),
            (row.get("social_signals") or "").strip(),
        ]
        evidence = " | ".join(bit for bit in evidence_bits if bit)[:500]
        confidence_raw = (row.get("confidence_score") or "").strip()
        try:
            confidence = int(float(confidence_raw)) if confidence_raw else (65 if not best_email else 85)
        except ValueError:
            confidence = 65 if not best_email else 85
        enriched = {
            "organization": organization,
            "contact_name": contact_name,
            "email": best_email,
            "domain": domain,
            "category": SOURCE_TYPE_TO_CATEGORY.get(source_type, "unknown"),
            "subcategory": (row.get("subcategory") or SOURCE_TYPE_TO_CATEGORY.get(source_type, "unknown")).strip(),
            "source_url": source_url,
            "website_url": website_url,
            "website_label": (row.get("website_label") or _website_label(website_url, domain)).strip(),
            "notes": evidence or decision_reason,
        }
        _store_candidate(
            conn,
            runs[source_type],
            f"CSV Import: {path.name}",
            source_type=source_type,
            source_name=(row.get("source_name") or path.stem.replace("_", " ").title()).strip(),
            enriched=enriched,
            confidence_score=confidence,
            auto_outcome="review_candidate",
            state=state,
            decision_reason=decision_reason,
        )
        imported += 1
    for source_type, run_id in runs.items():
        count = conn.execute(
            """
            SELECT COUNT(*)
            FROM discovery_candidates
            WHERE run_id = ?
            """,
            (run_id,),
        ).fetchone()[0]
        finalize_discovery_run(
            conn,
            run_id,
            "completed",
            int(count),
            json.dumps(
                {
                    "source_type": source_type,
                    "source_name": path.stem.replace("_", " ").title(),
                    "seed_urls": 0,
                    "sites_considered": 0,
                    "pages_fetched": 0,
                    "browser_fetches": 0,
                    "contact_pages_fetched": 0,
                    "candidates_seen": len(rows),
                    "accepted_rows": 0,
                    "inserted_rows": 0,
                    "review_candidate_rows": int(count),
                    "discarded_rows": 0,
                    "rejected_reasons": {},
                    "accepted_samples": [],
                    "csv_import": True,
                    "csv_path": str(path),
                },
                ensure_ascii=False,
            ),
        )
    return imported


def finalize_discovery_run(conn: sqlite3.Connection, run_id: int, status: str, result_count: int, notes: str = "") -> None:
    conn.execute(
        "UPDATE discovery_runs SET completed_at = ?, status = ?, result_count = ?, notes = ? WHERE id = ?",
        (utc_now_iso(), status, result_count, notes, run_id),
    )
    conn.commit()


def existing_duplicate_org(conn: sqlite3.Connection, organization: str) -> bool:
    key = normalize_organization(organization)
    if not key:
        return False
    rows = conn.execute("SELECT organization FROM contacts WHERE organization IS NOT NULL AND organization != ''").fetchall()
    return any(normalize_organization(row[0]) == key for row in rows)


def existing_contact_email(conn: sqlite3.Connection, email: str) -> bool:
    normalized = (email or "").strip().lower()
    if not normalized:
        return False
    row = conn.execute(
        """
        SELECT 1
        FROM contacts
        WHERE LOWER(COALESCE(email, '')) = ? OR LOWER(COALESCE(normalized_email, '')) = ?
        LIMIT 1
        """,
        (normalized, normalized),
    ).fetchone()
    return bool(row)


def suppressed_target(conn: sqlite3.Connection, email: str, domain: str, organization: str) -> str:
    email = (email or "").strip().lower()
    domain = (domain or "").strip().lower()
    organization_key = normalize_organization(organization)
    if email and conn.execute("SELECT 1 FROM suppression_list WHERE LOWER(COALESCE(email, '')) = ? LIMIT 1", (email,)).fetchone():
        return "suppressed email"
    if domain and conn.execute("SELECT 1 FROM suppression_list WHERE LOWER(COALESCE(domain, '')) = ? LIMIT 1", (domain,)).fetchone():
        return "suppressed domain"
    if organization_key:
        rows = conn.execute("SELECT organization FROM suppression_list WHERE organization IS NOT NULL AND organization != ''").fetchall()
        if any(normalize_organization(row[0]) == organization_key for row in rows):
            return "suppressed organization"
    return ""


def _candidate_identity_key(*, organization: str, email: str, website_url: str, domain: str) -> str:
    organization_key = normalize_organization(organization)
    email_key = normalize_email_literal(email)
    website_key = base_domain(website_url) or (domain or "").strip().lower()
    return "|".join(
        [
            email_key or organization_key,
            website_key,
        ]
    )


def active_discovery_org_count(conn: sqlite3.Connection) -> int:
    active_keys: set[str] = set()
    rows = conn.execute(
        """
        SELECT organization, domain, website_url, source_url, state, decision
        FROM discovery_candidates
        WHERE COALESCE(website_url, source_url, '') != ''
        """
    ).fetchall()
    for row in rows:
        item = dict(row)
        state = _effective_discovery_state(item)
        if state not in ACTIVE_DISCOVERY_STATES:
            continue
        key = _candidate_org_key(
            item.get("organization", ""),
            item.get("domain", ""),
            item.get("website_url") or item.get("source_url") or "",
        )
        if key:
            active_keys.add(key)
    return len(active_keys)


def _org_identity_snapshot(source: dict[str, object], page_bundle: dict[str, object]) -> dict[str, str]:
    seed_url = str(page_bundle["seed_url"])
    homepage_html = str(page_bundle["homepage_html"])
    website_url = _website_root(seed_url)
    domain = base_domain(website_url) or ""
    organization = extract_page_organization(homepage_html, seed_url) or _organization_from_domain(website_url)
    if _organization_needs_domain_fallback(organization):
        organization = _organization_from_domain(website_url)
    organization = _override_organization(seed_url, organization)
    text = compact_whitespace(" ".join(BeautifulSoup(homepage_html, "html.parser").stripped_strings))
    return {
        "organization": organization,
        "domain": domain,
        "subcategory": str(source.get("subcategory") or ""),
        "source_url": seed_url,
        "website_url": website_url,
        "website_label": _website_label(website_url, domain),
        "evidence_snippet": text[:280],
    }


def _org_exists_in_crm(conn: sqlite3.Connection, *, organization: str, domain: str) -> bool:
    organization_key = normalize_organization(organization)
    domain_key = (domain or "").strip().lower()
    if not organization_key and not domain_key:
        return False
        
    generic_domains = {
        "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "live.com", 
        "icloud.com", "aol.com", "proton.me", "protonmail.com", "mac.com",
        "me.com", "substack.com", "medium.com", "wix.com", "weebly.com"
    }

    rows = conn.execute(
        """
        SELECT organization, domain
        FROM contacts
        WHERE COALESCE(organization, '') != '' OR COALESCE(domain, '') != ''
        """
    ).fetchall()
    
    for row in rows:
        same_org = organization_key and normalize_organization(row["organization"]) == organization_key
        row_domain = (row["domain"] or "").strip().lower()
        same_domain = False
        
        if domain_key and row_domain == domain_key:
            if domain_key not in generic_domains:
                same_domain = True
            elif same_org or not organization_key:
                same_domain = True
                
        if same_org or same_domain:
            return True
            
    return False


def _discovery_org_history(conn: sqlite3.Connection, *, organization: str = "", domain: str = "") -> dict[str, str]:
    org_key = normalize_organization(organization)
    domain_key = (domain or "").strip().lower()
    
    if not org_key and not domain_key:
        return {}
        
    generic_domains = {
        "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "live.com", 
        "icloud.com", "aol.com", "proton.me", "protonmail.com", "mac.com",
        "me.com", "substack.com", "medium.com", "wix.com", "weebly.com"
    }

    rows = conn.execute(
        """
        SELECT organization, domain, website_url, source_url, state, decision, decision_reason
        FROM discovery_candidates
        WHERE COALESCE(website_url, source_url, '') != ''
        """
    ).fetchall()
    historical_reason = ""
    for row in rows:
        item = dict(row)
        row_org_key = normalize_organization(item.get("organization") or "")
        row_domain_key = (item.get("domain") or "").strip().lower()

        same_org = org_key and row_org_key == org_key
        same_domain = False
        
        if domain_key and row_domain_key == domain_key:
            if domain_key not in generic_domains:
                same_domain = True
            elif same_org or not org_key:
                same_domain = True
        
        if not (same_org or same_domain):
            continue

        state = _effective_discovery_state(item)
        reason = str(item.get("decision_reason") or "").strip()
        if state in ACTIVE_DISCOVERY_STATES:
            return {
                "novelty_status": "existing_backlog",
                "novelty_reason": reason or "organization already in the active discovery backlog",
            }
        historical_reason = reason or "organization already exists in prior discovery history"
    if historical_reason:
        return {
            "novelty_status": "known_discovery",
            "novelty_reason": historical_reason,
        }
    return {}


def _evaluate_org_novelty(
    conn: sqlite3.Connection,
    *,
    organization: str,
    domain: str,
    website_url: str,
    source_url: str,
) -> dict[str, object]:
    org_key = _candidate_org_key(organization, domain, website_url)
    if not org_key:
        return {
            "org_key": "",
            "novelty_status": "insufficient_identity",
            "novelty_score": 0,
            "novelty_reason": "missing organization identity",
            "blocked": True,
        }
    suppression = suppressed_target(conn, "", domain, organization)
    if suppression:
        return {
            "org_key": org_key,
            "novelty_status": "suppressed",
            "novelty_score": 0,
            "novelty_reason": suppression,
            "blocked": True,
        }
    conflict = outreach_conflict_status(
        conn,
        email="",
        domain=domain,
        organization=organization,
        source_url=website_url or source_url,
    )
    if conflict["blocked"]:
        return {
            "org_key": org_key,
            "novelty_status": "already_contacted",
            "novelty_score": 0,
            "novelty_reason": str(conflict["reason"] or "organization already contacted"),
            "blocked": True,
        }
    if _org_exists_in_crm(conn, organization=organization, domain=domain):
        return {
            "org_key": org_key,
            "novelty_status": "known_crm_org",
            "novelty_score": 10,
            "novelty_reason": "organization already exists in the CRM",
            "blocked": True,
        }
    history = _discovery_org_history(conn, organization=organization, domain=domain)
    if history:
        return {
            "org_key": org_key,
            "novelty_status": history["novelty_status"],
            "novelty_score": 20 if history["novelty_status"] == "existing_backlog" else 15,
            "novelty_reason": history["novelty_reason"],
            "blocked": True,
        }
    return {
        "org_key": org_key,
        "novelty_status": "novel",
        "novelty_score": 100,
        "novelty_reason": "new organization for discovery outreach",
        "blocked": False,
    }


def _store_org_candidate(
    conn: sqlite3.Connection,
    run_id: int,
    keyword: str,
    *,
    source_type: str,
    source_name: str,
    payload: dict[str, object],
) -> int | None:
    org_key = str(payload.get("org_key") or "").strip()
    if not org_key:
        return None
    now = utc_now_iso()
    existing = conn.execute(
        """
        SELECT id, created_at, first_seen_at
        FROM discovery_org_candidates
        WHERE org_key = ?
        LIMIT 1
        """,
        (org_key,),
    ).fetchone()
    values = (
        run_id,
        org_key,
        keyword,
        source_type,
        source_name,
        str(payload.get("organization") or ""),
        str(payload.get("domain") or ""),
        str(payload.get("subcategory") or ""),
        str(payload.get("source_url") or ""),
        str(payload.get("website_url") or ""),
        str(payload.get("website_label") or ""),
        str(payload.get("evidence_snippet") or "")[:500],
        str(payload.get("contact_method_hint") or ""),
        str(payload.get("novelty_status") or "novel"),
        int(payload.get("novelty_score") or 0),
        str(payload.get("novelty_reason") or ""),
        "blocked" if payload.get("blocked") else "active",
        existing["first_seen_at"] if existing and existing["first_seen_at"] else now,
        now,
        existing["created_at"] if existing else now,
        now,
    )
    if existing:
        conn.execute(
            """
            UPDATE discovery_org_candidates
            SET run_id = ?, org_key = ?, keyword = ?, source_type = ?, source_name = ?, organization = ?, domain = ?,
                subcategory = ?, source_url = ?, website_url = ?, website_label = ?, evidence_snippet = ?, contact_method_hint = ?,
                novelty_status = ?, novelty_score = ?, novelty_reason = ?, state = ?, first_seen_at = ?, last_seen_at = ?, updated_at = ?
            WHERE id = ?
            """,
            values[:-2] + (values[-1], existing["id"]),
        )
        return int(existing["id"])
    cursor = conn.execute(
        """
        INSERT INTO discovery_org_candidates (
            run_id, org_key, keyword, source_type, source_name, organization, domain, subcategory,
            source_url, website_url, website_label, evidence_snippet, contact_method_hint,
            novelty_status, novelty_score, novelty_reason, state, first_seen_at, last_seen_at, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        values,
    )
    return int(cursor.lastrowid)


def discovery_added_today(conn: sqlite3.Connection, *, today: date | None = None) -> int:
    wanted = (today or datetime.now(UTC).date()).isoformat()
    return int(
        conn.execute(
            """
            SELECT COUNT(DISTINCT COALESCE(NULLIF(LOWER(TRIM(organization)), ''), LOWER(TRIM(domain)), LOWER(TRIM(website_url)), LOWER(TRIM(source_url))))
            FROM discovery_candidates
            WHERE SUBSTR(COALESCE(created_at, ''), 1, 10) = ?
            """,
            (wanted,),
        ).fetchone()[0]
        or 0
    )


def discovery_last_refill_status(conn: sqlite3.Connection) -> dict[str, object] | None:
    row = conn.execute(
        """
        SELECT id, status, started_at, completed_at, summary_json, error_code, error_message
        FROM operations
        WHERE operation_type = 'daily_discovery_refill'
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    if row is None:
        return None
    summary = {}
    if row["summary_json"]:
        try:
            summary = json.loads(row["summary_json"])
        except json.JSONDecodeError:
            summary = {}
    return {
        "id": int(row["id"]),
        "status": row["status"],
        "started_at": row["started_at"],
        "completed_at": row["completed_at"],
        "summary": summary,
        "error_code": row["error_code"],
        "error_message": row["error_message"],
    }


def discovery_llm_budget_state(conn: sqlite3.Connection, config, *, current_day: date | None = None) -> dict[str, int]:
    today = (current_day or datetime.now(UTC).date()).isoformat()
    sync_name = f"{DISCOVERY_LLM_BUDGET_PREFIX}:{today}"
    row = conn.execute(
        "SELECT last_uid FROM sync_state WHERE sync_name = ?",
        (sync_name,),
    ).fetchone()
    used = int(row["last_uid"] or 0) if row and row["last_uid"] else 0
    return {
        "used": used,
        "remaining": max(0, int(config.discovery_llm_daily_budget_requests) - used),
        "budget": int(config.discovery_llm_daily_budget_requests),
    }


def daily_refill_sources(config) -> list[dict[str, object]]:
    sources: list[dict[str, object]] = []
    for source_type, source_name, filename in DAILY_REFILL_SOURCE_FILES:
        path = config.data_dir / filename
        if not path.exists():
            continue
        seed_urls = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not seed_urls:
            continue
        sources.append(
            {
                "source_type": source_type,
                "source_name": source_name,
                "seed_lines": seed_urls,
            }
        )
    return sources


def run_daily_discovery_refill(conn: sqlite3.Connection, config) -> dict[str, object]:
    existing_daily = conn.execute(
        "SELECT last_uid, last_run_at FROM sync_state WHERE sync_name = ?",
        (DISCOVERY_DAILY_SYNC_NAME,),
    ).fetchone()
    today = datetime.now(UTC).date().isoformat()
    if existing_daily and str(existing_daily["last_run_at"] or "").startswith(today):
        payload = _parse_daily_refill_payload(existing_daily["last_uid"])
        payload.setdefault("mode", "daily_refill")
        payload.setdefault("status", "skipped_already_ran_today")
        payload["skipped"] = True
        payload["skip_reason"] = "already_ran_today"
        return payload
    before_count = active_discovery_org_count(conn)
    target = int(config.discovery_target_active_orgs)
    if before_count >= target:
        return _record_daily_refill_skip(conn, before_count, target)

    source_runs: list[dict[str, object]] = []
    high_water = max(target, int(config.discovery_high_water_active_orgs))
    for source in daily_refill_sources(config):
        current_count = active_discovery_org_count(conn)
        if current_count >= high_water:
            break
        result = discover_targets(
            conn,
            config,
            [],
            source_type=str(source["source_type"]),
            source_name=str(source["source_name"]),
            seed_lines=list(source["seed_lines"]),
            run_deeper=False,
        )
        source_runs.append(
            {
                "source_type": source["source_type"],
                "source_name": source["source_name"],
                "candidate_rows": int(result.get("candidate_rows", 0)),
                "rejected_reasons": dict(result.get("rejected_reasons") or {}),
            }
        )
        if active_discovery_org_count(conn) >= target:
            break

    after_count = active_discovery_org_count(conn)
    payload = {
        "mode": "daily_refill",
        "status": "completed",
        "skipped": False,
        "skip_reason": "",
        "queue_org_count_before": before_count,
        "queue_org_count_after": after_count,
        "orgs_added": max(0, after_count - before_count),
        "sources_run": source_runs,
    }
    conn.execute(
        """
        INSERT INTO sync_state (sync_name, last_uid, last_run_at)
        VALUES (?, ?, ?)
        ON CONFLICT(sync_name) DO UPDATE SET last_uid = excluded.last_uid, last_run_at = excluded.last_run_at
        """,
        (DISCOVERY_DAILY_SYNC_NAME, json.dumps({"target": target, **payload}, ensure_ascii=False), utc_now_iso()),
    )
    conn.commit()
    return payload


def auto_review_discovery_candidates(
    conn: sqlite3.Connection,
    config,
    *,
    candidate_ids: list[int] | None = None,
    source_type: str | None = None,
    limit: int = 20,
    run_deeper: bool = False,
    operation_id: int | None = None,
    operation_started_at: str | None = None,
    progress_callback=None,
) -> dict[str, object]:
    candidates = _load_auto_review_candidates(conn, candidate_ids=candidate_ids, source_type=source_type, limit=limit)
    started_at = operation_started_at or utc_now_iso()
    run_label = f"Auto Review: {(source_type or 'Visible Backlog').strip() or 'Visible Backlog'}"
    run_id = insert_discovery_run(conn, run_label)
    counts: Counter[str] = Counter()
    items: list[dict[str, object]] = []
    processed_count = 0

    def _push_progress(current_item: dict[str, object] | None = None) -> None:
        if operation_id is None or progress_callback is None:
            return
        progress_callback(
            {
                "operation_type": "auto_review_discovery",
                "result": {
                    "overall_status": "running",
                    "started_at": started_at,
                    "completed_at": None,
                    "current_item": current_item,
                    "total_candidates": len(candidates),
                    "processed": processed_count,
                    "counts": dict(counts),
                    "items": items[-10:],
                },
            }
        )

    _push_progress()
    for index, candidate in enumerate(candidates, start=1):
        label = {
            "candidate_id": int(candidate["id"]),
            "organization": candidate.get("organization") or "",
            "validation_url": candidate.get("source_url") or candidate.get("website_url") or "",
            "index": index,
        }
        _push_progress(label)
        try:
            outcome = _auto_review_single_candidate(conn, config, run_id, candidate, run_label=run_label, run_deeper=run_deeper)
        except Exception as exc:  # pragma: no cover - defensive against live-network failures
            LOGGER.exception("Auto review failed for discovery candidate %s", candidate["id"])
            outcome = _mark_auto_review_retry(
                conn,
                candidate,
                f"Auto review failed while checking the validation page: {type(exc).__name__}.",
                review_note=f"Auto review failed for this candidate: {exc}",
            )
            outcome["error"] = str(exc)
        processed_count += 1
        counts[str(outcome.get("bucket") or "processed")] += 1
        counts["pages_fetched"] += int(outcome.get("pages_fetched", 0) or 0)
        counts["contact_pages_fetched"] += int(outcome.get("contact_pages_fetched", 0) or 0)
        items.append(outcome)
        conn.commit()

    summary = {
        "source_type": source_type or "",
        "source_name": run_label,
        "seed_urls": len(candidates),
        "sites_considered": len(candidates),
        "pages_fetched": int(counts.get("pages_fetched", 0)),
        "browser_fetches": 0,
        "contact_pages_fetched": int(counts.get("contact_pages_fetched", 0)),
        "candidates_seen": len(candidates),
        "accepted_rows": int(counts.get("ready_to_promote", 0)),
        "inserted_rows": int(counts.get("direct_contacts_added", 0)),
        "review_candidate_rows": int(counts.get("ready_to_promote", 0)) + int(counts.get("contact_form_ready", 0)),
        "discarded_rows": int(counts.get("reviewed", 0)) + int(counts.get("retry_later", 0)),
        "rejected_reasons": {},
        "accepted_samples": [
            {
                "organization": item.get("organization") or "",
                "candidate_id": item.get("candidate_id"),
                "action": item.get("action") or "",
            }
            for item in items[:5]
        ],
        "auto_review": True,
        "counts": dict(counts),
    }
    finalize_discovery_run(conn, run_id, "completed", int(counts.get("ready_to_promote", 0)) + int(counts.get("contact_form_ready", 0)), json.dumps(summary, ensure_ascii=False))
    result = {
        "overall_status": "completed",
        "started_at": started_at,
        "completed_at": utc_now_iso(),
        "total_candidates": len(candidates),
        "processed": len(items),
        "counts": dict(counts),
        "items": items,
        "run_id": run_id,
        "run_label": run_label,
    }
    if operation_id is not None and progress_callback is not None:
        progress_callback({"operation_type": "auto_review_discovery", "result": result}, status="completed")
    return result


def _load_auto_review_candidates(
    conn: sqlite3.Connection,
    *,
    candidate_ids: list[int] | None,
    source_type: str | None,
    limit: int,
) -> list[dict[str, object]]:
    if candidate_ids:
        wanted = [int(item) for item in candidate_ids if int(item or 0) > 0]
        if not wanted:
            return []
        placeholders = ",".join("?" for _ in wanted)
        rows = conn.execute(
            f"""
            SELECT *
            FROM discovery_candidates
            WHERE id IN ({placeholders})
            """,
            wanted,
        ).fetchall()
        by_id = {int(row["id"]): dict(row) for row in rows}
        ordered = [by_id[item] for item in wanted if item in by_id]
    else:
        params: list[object] = []
        query = """
            SELECT *
            FROM discovery_candidates
            WHERE state IN ('pending', 'researching', 'retry_later', 'reviewed_keep')
              AND COALESCE(promoted_contact_id, 0) = 0
              AND COALESCE(source_url, website_url, '') != ''
        """
        if source_type:
            query += " AND COALESCE(source_type, '') = ?"
            params.append(source_type)
        query += """
            ORDER BY
                CASE COALESCE(state, '')
                    WHEN 'ready_to_promote' THEN 0
                    WHEN 'reviewed_keep' THEN 1
                    WHEN 'researching' THEN 2
                    WHEN 'pending' THEN 3
                    WHEN 'retry_later' THEN 4
                    ELSE 5
                END,
                COALESCE(confidence_score, 0) DESC,
                COALESCE(updated_at, created_at, '') DESC
            LIMIT ?
        """
        params.append(max(1, int(limit or 20)))
        ordered = [dict(row) for row in conn.execute(query, params).fetchall()]
    filtered: list[dict[str, object]] = []
    for row in ordered:
        state = str(row.get("state") or "").strip().lower() or "pending"
        if state not in AUTO_REVIEW_DISCOVERY_STATES:
            continue
        if not (row.get("source_url") or row.get("website_url")):
            continue
        filtered.append(row)
    return filtered[: max(1, int(limit or len(filtered) or 1))]


def _append_review_note(existing: str, note: str) -> str:
    existing_clean = compact_whitespace(existing or "")
    note_clean = compact_whitespace(note or "")
    if not note_clean:
        return existing_clean
    timestamped = f"{utc_now_iso()[:10]} auto review: {note_clean}"
    if not existing_clean:
        return timestamped
    if note_clean.lower() in existing_clean.lower():
        return existing_clean
    return f"{existing_clean}\n{timestamped}"


def _update_discovery_candidate_row(
    conn: sqlite3.Connection,
    candidate: dict[str, object],
    *,
    state: str | None = None,
    decision_reason: str | None = None,
    review_note: str | None = None,
    email: object = _UNSET,
    contact_name: object = _UNSET,
    source_url: object = _UNSET,
    website_url: object = _UNSET,
    website_label: object = _UNSET,
    evidence_snippet: object = _UNSET,
    confidence_score: object = _UNSET,
    auto_outcome: object = _UNSET,
) -> bool:
    row = dict(candidate)
    next_email = row.get("email", "") if email is _UNSET else str(email or "").strip()
    next_contact_name = row.get("contact_name", "") if contact_name is _UNSET else str(contact_name or "").strip()
    next_source_url = row.get("source_url", "") if source_url is _UNSET else str(source_url or "").strip()
    next_website_url = row.get("website_url", "") if website_url is _UNSET else str(website_url or "").strip()
    next_website_label = row.get("website_label", "") if website_label is _UNSET else str(website_label or "").strip()
    next_evidence = row.get("evidence_snippet", "") if evidence_snippet is _UNSET else str(evidence_snippet or "").strip()[:500]
    next_confidence = row.get("confidence_score", 0) if confidence_score is _UNSET else int(confidence_score or 0)
    next_auto_outcome = row.get("auto_outcome", "") if auto_outcome is _UNSET else str(auto_outcome or "").strip()
    next_state = (state or row.get("state") or "pending").strip().lower()
    next_reason = compact_whitespace(decision_reason or row.get("decision_reason") or "")
    next_review_notes = _append_review_note(str(row.get("review_notes") or ""), str(review_note or ""))
    next_domain = extract_domain(next_email)
    if not next_domain:
        next_domain = base_domain(next_website_url or next_source_url) or str(row.get("domain") or "").strip().lower()
    next_key = _candidate_identity_key(
        organization=str(row.get("organization") or ""),
        email=next_email,
        website_url=next_website_url or next_source_url,
        domain=next_domain,
    )
    conflict = conn.execute(
        "SELECT id FROM discovery_candidates WHERE candidate_key = ? AND id != ? LIMIT 1",
        (next_key, int(row["id"])),
    ).fetchone()
    if conflict is not None:
        return False
    conn.execute(
        """
        UPDATE discovery_candidates
        SET candidate_key = ?,
            contact_name = ?,
            email = ?,
            domain = ?,
            source_url = ?,
            website_url = ?,
            website_label = ?,
            evidence_snippet = ?,
            confidence_score = ?,
            auto_outcome = ?,
            decision = ?,
            decision_reason = ?,
            state = ?,
            review_notes = ?,
            last_seen_at = ?,
            updated_at = ?
        WHERE id = ?
        """,
        (
            next_key,
            next_contact_name,
            next_email,
            next_domain,
            next_source_url,
            next_website_url,
            next_website_label or _website_label(next_website_url or next_source_url, next_domain),
            next_evidence,
            next_confidence,
            next_auto_outcome,
            _state_to_discovery_decision(next_state),
            next_reason,
            next_state,
            next_review_notes,
            utc_now_iso(),
            utc_now_iso(),
            int(row["id"]),
        ),
    )
    return True


def _auto_review_source(candidate: dict[str, object]) -> dict[str, object]:
    return {
        "source_type": str(candidate.get("source_type") or "educators"),
        "source_name": str(candidate.get("source_name") or "Discovery Backlog"),
        "subcategory": str(candidate.get("subcategory") or candidate.get("category") or "education"),
    }


def _mark_auto_review_retry(
    conn: sqlite3.Connection,
    candidate: dict[str, object],
    reason: str,
    *,
    review_note: str = "",
) -> dict[str, object]:
    _update_discovery_candidate_row(
        conn,
        candidate,
        state="retry_later",
        decision_reason=reason,
        review_note=review_note or reason,
        auto_outcome="auto_review_retry_later",
    )
    return {
        "candidate_id": int(candidate["id"]),
        "organization": candidate.get("organization") or "",
        "action": "retry_later",
        "bucket": "retry_later",
        "message": reason,
        "pages_fetched": 0,
        "contact_pages_fetched": 0,
    }


def _page_bundle_metrics(page_bundle: dict[str, object]) -> dict[str, int]:
    extra_pages = list(page_bundle.get("extra_pages") or [])
    page_urls = [str(page_bundle.get("seed_url") or "")] + [str(item[0] or "") for item in extra_pages if item]
    contact_like = sum(
        1
        for url in page_urls
        if any(token in url.lower() for token in ("/contact", "contact-us", "/about", "/staff", "/team", "/faculty", "/directory"))
    )
    return {
        "pages_fetched": len([url for url in page_urls if url]),
        "contact_pages_fetched": contact_like,
    }


def _auto_review_single_candidate(
    conn: sqlite3.Connection,
    config,
    run_id: int,
    candidate: dict[str, object],
    *,
    run_label: str,
    run_deeper: bool,
) -> dict[str, object]:
    validation_url = str(candidate.get("source_url") or candidate.get("website_url") or "").strip()
    if not validation_url:
        return _mark_auto_review_retry(conn, candidate, "Auto review skipped because this lead has no validation page URL.")
    source = _auto_review_source(candidate)
    try:
        page_bundle = _fetch_site_bundle(validation_url, config, run_deeper=run_deeper)
    except Exception as exc:
        return _mark_auto_review_retry(
            conn,
            candidate,
            f"Auto review could not fetch the validation page ({type(exc).__name__}).",
            review_note=f"Fetch failed for {validation_url}: {exc}",
        )
    page_metrics = _page_bundle_metrics(page_bundle)
    direct_candidates = _site_candidates(source, page_bundle, config)
    current_email = normalize_email_literal(str(candidate.get("email") or ""))
    max_candidates = max(1, min(int(getattr(config, "discovery_max_active_emails_per_org", 3) or 3), 3))
    vetted: list[tuple[dict[str, object], int]] = []
    for raw_candidate, page_html in direct_candidates:
        enriched = enrich_contact(
            raw_candidate,
            config.scoring_rules,
            is_duplicate_org=existing_duplicate_org(conn, raw_candidate.get("organization", "")),
        )
        enriched["website_url"] = raw_candidate.get("website_url") or raw_candidate.get("source_url") or ""
        enriched["website_label"] = _website_label(str(enriched["website_url"]), raw_candidate.get("domain", ""))
        confidence = _candidate_confidence(enriched, str(source["source_type"]))
        duplicate_reason = suppressed_target(
            conn,
            enriched.get("email", ""),
            enriched.get("domain", ""),
            enriched.get("organization", ""),
        )
        if duplicate_reason:
            continue
        conflict = outreach_conflict_status(
            conn,
            email=enriched.get("email", ""),
            domain=enriched.get("domain", ""),
            organization=enriched.get("organization", ""),
            source_url=enriched.get("website_url") or enriched.get("source_url") or "",
        )
        normalized_email = normalize_email_literal(enriched.get("email", ""))
        if conflict["blocked"] and normalized_email != current_email:
            continue
        if existing_contact_email(conn, enriched.get("email", "")) and normalized_email != current_email:
            continue
        allowed, reason = qualifies_discovery_candidate(enriched, page_html, config, conn=conn)
        if not allowed:
            continue
        vetted.append((enriched, confidence))
    if vetted:
        found_emails: set[str] = set()
        inserted_siblings = 0
        for enriched, confidence in vetted[:max_candidates]:
            stored_id = _store_candidate(
                conn,
                run_id,
                run_label,
                source_type=str(source["source_type"]),
                source_name=str(source["source_name"]),
                enriched=enriched,
                confidence_score=confidence,
                auto_outcome="auto_review_confirmed",
                state="ready_to_promote",
                decision_reason="Auto review found a direct outreach email on the validation page.",
            )
            found_emails.add(normalize_email_literal(enriched.get("email", "")))
            if stored_id != int(candidate["id"]):
                inserted_siblings += 1
        if current_email and current_email in found_emails:
            _update_discovery_candidate_row(
                conn,
                candidate,
                state="ready_to_promote",
                decision_reason="Auto review confirmed this contact on the validation page.",
                review_note=f"Validated {current_email} from {validation_url}.",
                auto_outcome="auto_review_confirmed",
            )
            return {
                "candidate_id": int(candidate["id"]),
                "organization": candidate.get("organization") or "",
                "action": "confirmed_contact",
                "bucket": "ready_to_promote",
                "message": "Auto review confirmed the current contact and marked it ready to promote.",
                "sibling_contacts_added": inserted_siblings,
                **page_metrics,
            }
        _update_discovery_candidate_row(
            conn,
            candidate,
            state="reviewed",
            decision_reason="Auto review found more specific direct contact rows on the validation page.",
            review_note=f"Auto review found {len(found_emails)} direct contact(s) on {validation_url}. Use the sibling row(s) instead of this placeholder.",
            auto_outcome="auto_review_replaced",
        )
        return {
            "candidate_id": int(candidate["id"]),
            "organization": candidate.get("organization") or "",
            "action": "direct_contacts_added",
            "bucket": "direct_contacts_added",
            "message": f"Auto review found {len(found_emails)} direct contact(s) and moved this older row out of the active queue.",
            "sibling_contacts_added": inserted_siblings or len(found_emails),
            **page_metrics,
        }
    manual_candidate = _manual_review_candidate(source, page_bundle)
    if manual_candidate:
        manual_notes = str(manual_candidate.get("notes") or "")
        if "contact form" in manual_notes.lower():
            if _update_discovery_candidate_row(
                conn,
                candidate,
                email="contact form",
                source_url=manual_candidate.get("source_url", validation_url),
                website_url=manual_candidate.get("website_url", candidate.get("website_url", "")),
                website_label=manual_candidate.get("website_label", candidate.get("website_label", "")),
                evidence_snippet=manual_notes,
                confidence_score=max(int(candidate.get("confidence_score") or 0), _candidate_confidence(manual_candidate, str(source["source_type"]))),
                auto_outcome="auto_review_contact_form",
                state="ready_to_promote",
                decision_reason="Auto review found a contact form on the validation page.",
                review_note=manual_notes,
            ):
                return {
                    "candidate_id": int(candidate["id"]),
                    "organization": candidate.get("organization") or "",
                    "action": "contact_form_ready",
                    "bucket": "contact_form_ready",
                    "message": "Auto review found a contact form and made this lead ready for the contact-form workflow.",
                    **page_metrics,
                }
        _update_discovery_candidate_row(
            conn,
            candidate,
            state="researching",
            decision_reason="Auto review found a protected or hidden contact path that still needs manual extraction.",
            review_note=manual_notes,
            auto_outcome="auto_review_manual_review",
        )
        return {
            "candidate_id": int(candidate["id"]),
            "organization": candidate.get("organization") or "",
            "action": "manual_review",
            "bucket": "researching",
            "message": "Auto review found a manual extraction path but not a direct outreach email.",
            **page_metrics,
        }
    outcome = _mark_auto_review_retry(
        conn,
        candidate,
        "Auto review could not confirm a direct outreach contact on the validation page.",
        review_note=f"Checked {validation_url} but did not find a direct email or a contact-form path worth queueing.",
    )
    outcome.update(page_metrics)
    return outcome


def _record_daily_refill_skip(conn: sqlite3.Connection, before_count: int, target: int) -> dict[str, object]:
    payload = {
        "mode": "daily_refill",
        "status": "skipped_backlog_full",
        "skipped": True,
        "skip_reason": "skipped_backlog_full",
        "queue_org_count_before": before_count,
        "queue_org_count_after": before_count,
        "orgs_added": 0,
        "sources_run": [],
    }
    conn.execute(
        """
        INSERT INTO sync_state (sync_name, last_uid, last_run_at)
        VALUES (?, ?, ?)
        ON CONFLICT(sync_name) DO UPDATE SET last_uid = excluded.last_uid, last_run_at = excluded.last_run_at
        """,
        (DISCOVERY_DAILY_SYNC_NAME, json.dumps({"target": target, **payload}, ensure_ascii=False), utc_now_iso()),
    )
    conn.commit()
    return payload


def _parse_daily_refill_payload(raw: str | None) -> dict[str, object]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def qualifies_discovery_candidate(
    enriched: dict,
    page_html: str,
    config,
    now: datetime | None = None,
    *,
    conn: sqlite3.Connection | None = None,
    llm_usage: Counter[str] | None = None,
) -> tuple[bool, str]:
    now = now or datetime.now(UTC)
    subcategory = (enriched.get("subcategory") or "").strip().lower()
    website_url = (enriched.get("website_url") or enriched.get("source_url") or "").strip()
    if config.discovery_require_email and not enriched.get("email"):
        return False, "missing email"
    if not website_url:
        return False, "missing website"
    if not enriched.get("organization"):
        return False, "missing organization"
    if subcategory not in config.discovery_allowed_subcategories:
        return False, f"subcategory not allowed: {subcategory or 'unknown'}"
    if subcategory == "stem_influencer" and config.discovery_require_recent_influencers:
        page_date = extract_page_date(page_html)
        if not page_date:
            return False, "missing recent activity date"
        recent_cutoff = datetime.fromisoformat(page_date).date()
        if (now.date() - recent_cutoff).days > config.discovery_influencer_recent_days:
            return False, "influencer activity older than allowed window"

    # Optional LLM relevance gate for discovery. Disabled by default to avoid
    # spending model requests on unpromoted leads during broad sweeps.
    if page_html and getattr(config, "discovery_use_llm_relevance", False):
        try:
            soup = BeautifulSoup(page_html, "html.parser")
            page_text = " ".join(soup.stripped_strings)[:3000]
            if page_text.strip():
                if conn is not None:
                    budget = discovery_llm_budget_state(conn, config)
                    if budget["remaining"] <= 0:
                        return True, ""
                prompt = f"""
We are running an educational outreach program for a STEM alphabet picture book about refining logic and engineering.
Target Subcategory: {subcategory}
Target URL: {website_url}
Target Organization: {enriched.get('organization')}

Website content snippet:
{page_text}

Is this website genuinely relevant for an educational or STEM outreach pitch (e.g. is it a real school, educator, STEM influencer, relevant publication, museum, or advocacy group)?
If it is just a completely unrelated business, a spam aggregator, an empty template, or primarily selling unrelated B2B software, answer NO.
If it seems like a reasonable fit, answer YES.
Reply ONLY with the word YES or NO.
"""
                response, metadata = generate_text_with_metadata(
                    prompt,
                    system_instruction="You are a binary classification API. Answer ONLY YES or NO.",
                    model=getattr(config, "llm_models_discovery", None),
                )
                if conn is not None:
                    _increment_discovery_llm_budget(conn)
                    log_ai_call(
                        conn,
                        task_type="discovery_assist",
                        status="success",
                        model=str(metadata.get("model") or ""),
                    )
                if llm_usage is not None:
                    llm_usage["requests"] += 1
                    model_name = str(metadata.get("model") or "")
                    if model_name:
                        llm_usage[f"model:{model_name}"] += 1
                response = response.strip().upper()
                if "NO" in response:
                    return False, "LLM evaluated as irrelevant or spam"
        except Exception:
            pass  # fallback to accept if LLM fails

    return True, ""


def discover_targets(
    conn: sqlite3.Connection,
    config,
    keywords: list[str] | None = None,
    *,
    source_type: str | None = None,
    source_name: str | None = None,
    seed_lines: list[str] | None = None,
    run_deeper: bool = False,
) -> dict[str, object]:
    keywords = list(keywords or [])
    sources = _resolve_sources(keywords, source_type, source_name, seed_lines)
    keyword_sources = _keyword_search_sources(keywords, source_type=source_type, source_name=source_name, config=config)
    if keyword_sources:
        sources.extend(keyword_sources)
    if not sources:
        return _empty_discovery_result(config, "No curated source matched the current request.")

    discovered_rows: list[dict] = []
    candidate_rows: list[dict] = []
    keyword_summaries: list[dict] = []
    overall_rejections: Counter[str] = Counter()

    for source in sources:
        run_label = source["source_name"]
        run_id = insert_discovery_run(conn, run_label)
        run_metrics = {
            "source_type": source["source_type"],
            "source_name": source["source_name"],
            "seed_urls": len(source["seed_urls"]),
            "sites_considered": 0,
            "orgs_considered": 0,
            "novel_orgs": 0,
            "non_novel_orgs": 0,
            "pages_fetched": 0,
            "browser_fetches": 0,
            "contact_pages_fetched": 0,
            "candidates_seen": 0,
            "accepted_rows": 0,
            "inserted_rows": 0,
            "review_candidate_rows": 0,
            "discarded_rows": 0,
            "rejected_reasons": Counter(),
            "accepted_samples": [],
        }
        try:
            per_source_seen: set[tuple[str, str, str]] = set()
            for seed_url in source["seed_urls"]:
                if not is_allowed_url(seed_url, config.discovery_allowed_domains, config.discovery_blocked_domains):
                    run_metrics["rejected_reasons"]["blocked seed domain"] += 1
                    continue
                run_metrics["sites_considered"] += 1
                try:
                    page_bundle = _fetch_site_bundle(seed_url, config, run_deeper=run_deeper)
                except Exception as exc:  # pragma: no cover - live-network behavior
                    LOGGER.debug("Discovery fetch failed for %s", seed_url, exc_info=True)
                    run_metrics["rejected_reasons"][f"fetch failed: {type(exc).__name__}"] += 1
                    continue
                run_metrics["pages_fetched"] += 1
                run_metrics["browser_fetches"] += int(page_bundle["homepage_via"] == "browser")
                run_metrics["contact_pages_fetched"] += len(page_bundle["extra_pages"])
                run_metrics["browser_fetches"] += sum(1 for _, _, via in page_bundle["extra_pages"] if via == "browser")
                org_snapshot = _org_identity_snapshot(source, page_bundle)
                novelty = _evaluate_org_novelty(
                    conn,
                    organization=str(org_snapshot.get("organization") or ""),
                    domain=str(org_snapshot.get("domain") or ""),
                    website_url=str(org_snapshot.get("website_url") or ""),
                    source_url=str(org_snapshot.get("source_url") or ""),
                )
                org_record = {**org_snapshot, **novelty, "contact_method_hint": ""}
                run_metrics["orgs_considered"] += 1
                if novelty["blocked"]:
                    run_metrics["non_novel_orgs"] += 1
                    reason = str(novelty["novelty_reason"] or novelty["novelty_status"] or "non_novel_org")
                    run_metrics["rejected_reasons"][reason] += 1
                    overall_rejections[reason] += 1
                    _store_org_candidate(
                        conn,
                        run_id,
                        run_label,
                        source_type=source["source_type"],
                        source_name=source["source_name"],
                        payload=org_record,
                    )
                    continue
                run_metrics["novel_orgs"] += 1

                site_candidates = _site_candidates(source, page_bundle, config)
                if not site_candidates:
                    run_metrics["rejected_reasons"]["no direct email found"] += 1
                    manual_candidate = _manual_review_candidate(source, page_bundle)
                    if manual_candidate:
                        manual_notes = str(manual_candidate.get("notes") or "")
                        if "contact form" in manual_notes.lower():
                            org_record["contact_method_hint"] = "contact_form"
                        elif manual_notes:
                            org_record["contact_method_hint"] = "manual_review"
                        org_record["source_url"] = manual_candidate.get("source_url") or org_record["source_url"]
                        org_record["website_url"] = manual_candidate.get("website_url") or org_record["website_url"]
                        org_record["website_label"] = manual_candidate.get("website_label") or org_record["website_label"]
                        org_record["evidence_snippet"] = manual_notes[:500] or str(org_record.get("evidence_snippet") or "")
                    _store_org_candidate(
                        conn,
                        run_id,
                        run_label,
                        source_type=source["source_type"],
                        source_name=source["source_name"],
                        payload=org_record,
                    )
                    if manual_candidate:
                        confidence = _candidate_confidence(manual_candidate, source["source_type"])
                        candidate_rows.append(
                            {
                                **manual_candidate,
                                "confidence_score": confidence,
                                "decision_reason": "manual extraction needed from protected or hidden email page",
                                "auto_outcome": "review_candidate",
                                "source_type": source["source_type"],
                                "source_name": source["source_name"],
                            }
                        )
                        run_metrics["review_candidate_rows"] += 1
                        _store_candidate(
                            conn,
                            run_id,
                            run_label,
                            source_type=source["source_type"],
                            source_name=source["source_name"],
                            enriched=manual_candidate,
                            confidence_score=confidence,
                            auto_outcome="review_candidate",
                            state="researching",
                            decision_reason="manual extraction needed from protected or hidden email page",
                        )
                    continue
                org_record["contact_method_hint"] = "direct_email"
                _store_org_candidate(
                    conn,
                    run_id,
                    run_label,
                    source_type=source["source_type"],
                    source_name=source["source_name"],
                    payload=org_record,
                )

                for raw_candidate, page_html in site_candidates:
                    dedupe_key = (
                        normalize_organization(raw_candidate.get("organization", "")),
                        (raw_candidate.get("email") or "").strip().lower(),
                        (raw_candidate.get("website_url") or raw_candidate.get("source_url") or "").strip().lower(),
                    )
                    if dedupe_key in per_source_seen:
                        run_metrics["rejected_reasons"]["duplicate in run"] += 1
                        continue
                    per_source_seen.add(dedupe_key)
                    run_metrics["candidates_seen"] += 1
                    enriched = enrich_contact(
                        raw_candidate,
                        config.scoring_rules,
                        is_duplicate_org=existing_duplicate_org(conn, raw_candidate.get("organization", "")),
                    )
                    enriched["website_url"] = raw_candidate.get("website_url") or raw_candidate.get("source_url") or ""
                    enriched["website_label"] = _website_label(enriched["website_url"], raw_candidate.get("domain", ""))
                    confidence = _candidate_confidence(enriched, source["source_type"])
                    duplicate_reason = suppressed_target(
                        conn,
                        enriched.get("email", ""),
                        enriched.get("domain", ""),
                        enriched.get("organization", ""),
                    )
                    if duplicate_reason:
                        run_metrics["discarded_rows"] += 1
                        run_metrics["rejected_reasons"][duplicate_reason] += 1
                        overall_rejections[duplicate_reason] += 1
                        _store_candidate(
                            conn,
                            run_id,
                            run_label,
                            source_type=source["source_type"],
                            source_name=source["source_name"],
                            enriched=enriched,
                            confidence_score=confidence,
                            auto_outcome="discard",
                            state="junk",
                            decision_reason=duplicate_reason,
                        )
                        continue
                    conflict = outreach_conflict_status(
                        conn,
                        email=enriched.get("email", ""),
                        domain=enriched.get("domain", ""),
                        organization=enriched.get("organization", ""),
                        source_url=enriched.get("website_url") or enriched.get("source_url") or "",
                    )
                    if conflict["blocked"]:
                        reason = str(conflict["reason"] or "already_contacted")
                        blocked_state = "suppressed" if reason.startswith("suppressed") or "declined" in reason else "reviewed_skip"
                        run_metrics["discarded_rows"] += 1
                        run_metrics["rejected_reasons"][reason] += 1
                        overall_rejections[reason] += 1
                        _store_candidate(
                            conn,
                            run_id,
                            run_label,
                            source_type=source["source_type"],
                            source_name=source["source_name"],
                            enriched=enriched,
                            confidence_score=confidence,
                            auto_outcome="discard",
                            state=blocked_state,
                            decision_reason=reason,
                        )
                        continue
                    if existing_contact_email(conn, enriched.get("email", "")):
                        run_metrics["discarded_rows"] += 1
                        run_metrics["rejected_reasons"]["already known email"] += 1
                        overall_rejections["already known email"] += 1
                        _store_candidate(
                            conn,
                            run_id,
                            run_label,
                            source_type=source["source_type"],
                            source_name=source["source_name"],
                            enriched=enriched,
                            confidence_score=confidence,
                            auto_outcome="discard",
                            state="junk",
                            decision_reason="already known email",
                        )
                        continue
                    llm_usage = run_metrics.setdefault("llm_usage", Counter())
                    allowed, reason = qualifies_discovery_candidate(enriched, page_html, config, conn=conn, llm_usage=llm_usage)
                    if not allowed:
                        run_metrics["discarded_rows"] += 1
                        run_metrics["rejected_reasons"][reason or "discarded"] += 1
                        overall_rejections[reason or "discarded"] += 1
                        _store_candidate(
                            conn,
                            run_id,
                            run_label,
                            source_type=source["source_type"],
                            source_name=source["source_name"],
                            enriched=enriched,
                            confidence_score=confidence,
                            auto_outcome="discard",
                            state="junk",
                            decision_reason=reason or "discarded",
                        )
                        continue

                    run_metrics["review_candidate_rows"] += 1
                    candidate_rows.append(
                        {
                            **enriched,
                            "confidence_score": confidence,
                            "decision_reason": "email-qualified curated lead",
                            "auto_outcome": "review_candidate",
                            "source_type": source["source_type"],
                            "source_name": source["source_name"],
                        }
                    )
                    _store_candidate(
                        conn,
                        run_id,
                        run_label,
                        source_type=source["source_type"],
                        source_name=source["source_name"],
                        enriched=enriched,
                        confidence_score=confidence,
                        auto_outcome="review_candidate",
                        state="pending",
                        decision_reason="email-qualified curated lead",
                    )
                    if len(run_metrics["accepted_samples"]) < 5:
                        run_metrics["accepted_samples"].append(
                            {
                                "organization": enriched.get("organization", ""),
                                "email": enriched.get("email", ""),
                                "contact_name": enriched.get("contact_name", ""),
                                "website_url": enriched.get("website_url", ""),
                                "subcategory": enriched.get("subcategory", ""),
                            }
                        )

            summary = {
                **run_metrics,
                "rejected_reasons": dict(run_metrics["rejected_reasons"]),
                "llm_usage": {
                    "requests": int(run_metrics.get("llm_usage", Counter()).get("requests", 0)),
                    "models_used": {
                        key.split("model:", 1)[1]: int(value)
                        for key, value in run_metrics.get("llm_usage", Counter()).items()
                        if key.startswith("model:")
                    },
                },
            }
            keyword_summaries.append(summary)
            finalize_discovery_run(conn, run_id, "completed", run_metrics["review_candidate_rows"], json.dumps(summary, ensure_ascii=False))
        except Exception as exc:  # pragma: no cover - defensive
            LOGGER.exception("Curated discovery failed for %s", run_label)
            finalize_discovery_run(conn, run_id, "failed", 0, json.dumps({"error": str(exc)}, ensure_ascii=False))
            keyword_summaries.append(
                {
                    **run_metrics,
                    "status": "failed",
                    "error": str(exc),
                    "rejected_reasons": dict(run_metrics["rejected_reasons"]),
                }
            )

    new_targets_path = config.data_dir / "new_targets.csv"
    enriched_path = config.data_dir / "enriched_contacts.csv"
    fields = [
        "source_type",
        "source_name",
        "organization",
        "contact_name",
        "email",
        "category",
        "subcategory",
        "website_url",
        "source_url",
        "notes",
        "priority_score",
        "priority_label",
    ]
    write_csv(new_targets_path, discovered_rows, fields)
    write_csv(enriched_path, candidate_rows, fields + ["confidence_score", "decision_reason", "auto_outcome"])
    categories = Counter(row.get("subcategory") or row.get("category") or "unknown" for row in candidate_rows)
    return {
        "new_targets": len(discovered_rows),
        "processed": len(candidate_rows),
        "candidate_rows": len(candidate_rows),
        "missing_email": 0,
        "categories": dict(categories),
        "keyword_runs": keyword_summaries,
        "rejected_reasons": dict(overall_rejections),
        "new_targets_path": str(new_targets_path),
        "enriched_path": str(enriched_path),
        "source_type": source_type or "",
        "source_name": source_name or "",
    }


def _empty_discovery_result(config, reason: str) -> dict[str, object]:
    new_targets_path = config.data_dir / "new_targets.csv"
    enriched_path = config.data_dir / "enriched_contacts.csv"
    write_csv(new_targets_path, [], ["organization", "email"])
    write_csv(enriched_path, [], ["organization", "email"])
    return {
        "new_targets": 0,
        "processed": 0,
        "candidate_rows": 0,
        "missing_email": 0,
        "categories": {},
        "keyword_runs": [],
        "rejected_reasons": {"no_sources": 1},
        "new_targets_path": str(new_targets_path),
        "enriched_path": str(enriched_path),
        "message": reason,
    }


def _resolve_sources(
    keywords: list[str],
    source_type: str | None,
    source_name: str | None,
    seed_lines: list[str] | None,
) -> list[dict[str, object]]:
    resolved: list[dict[str, object]] = []
    manual = manual_seed_source(source_type or _source_type_from_keywords(keywords) or "museums", seed_lines or [])
    if manual is not None:
        resolved.append(
            {
                "key": manual.key,
                "source_type": manual.source_type,
                "source_name": manual.source_name,
                "subcategory": manual.subcategory,
                "seed_urls": list(manual.seed_urls),
            }
        )
    if not keywords or source_name:
        curated = get_curated_sources(source_type=source_type or _source_type_from_keywords(keywords), source_name=source_name)
        for source in curated:
            resolved.append(
                {
                    "key": source.key,
                    "source_type": source.source_type,
                    "source_name": source.source_name,
                    "subcategory": source.subcategory,
                    "seed_urls": list(source.seed_urls),
                }
            )
    if not resolved and not source_type and not source_name and not seed_lines:
        resolved = [
            {
                "key": source.key,
                "source_type": source.source_type,
                "source_name": source.source_name,
                "subcategory": source.subcategory,
                "seed_urls": list(source.seed_urls),
            }
            for source in get_curated_sources()
        ]
    return resolved


def _keyword_search_sources(
    keywords: list[str],
    *,
    source_type: str | None,
    source_name: str | None,
    config,
) -> list[dict[str, object]]:
    if not keywords:
        return []
    resolved_type = source_type or _source_type_from_keywords(keywords) or "educators"
    subcategory = SOURCE_TYPE_TO_SUBCATEGORY.get(resolved_type, "education")
    sources: list[dict[str, object]] = []
    max_urls = max(1, int(getattr(config, "discovery_max_pages_per_keyword", 5) or 5))
    result_pages = max(1, int(getattr(config, "discovery_search_result_pages", 2) or 2))
    for keyword in keywords:
        try:
            seed_urls = search_keyword(
                keyword,
                config.discovery_user_agent,
                config.discovery_timeout_seconds,
                result_pages=result_pages,
            )[:max_urls]
        except Exception:
            LOGGER.debug("Keyword discovery search failed for %s", keyword, exc_info=True)
            continue
        if not seed_urls:
            continue
        label = source_name or f"Keyword Search: {keyword}"
        sources.append(
            {
                "key": f"keyword:{resolved_type}:{keyword}",
                "source_type": resolved_type,
                "source_name": label,
                "subcategory": subcategory,
                "seed_urls": seed_urls,
            }
        )
    return sources


def _source_type_from_keywords(keywords: list[str]) -> str:
    text = " ".join(keywords).lower()
    if any(token in text for token in ("museum", "science center", "science museum")):
        return "museums"
    if any(token in text for token in ("magazine", "publication", "refining", "oil", "gas")):
        return "publications"
    if any(token in text for token in ("educator", "teacher", "curriculum", "classroom", "science learning")):
        return "educators"
    if any(token in text for token in ("advocacy", "petroleum council", "oil association", "energy producers", "producer group")):
        return "advocacy"
    if any(token in text for token in ("government", "regulator", "commission", "energy office", "oil conservation", "agency")):
        return "government"
    if any(token in text for token in ("influencer", "creator", "stem", "science kids")):
        return "influencers"
    return ""


def _fetch_site_bundle(seed_url: str, config, run_deeper: bool) -> dict[str, object]:
    homepage_html, homepage_via = fetch_url_with_fallback(seed_url, config.discovery_user_agent, config.discovery_timeout_seconds)
    if page_looks_blocked(homepage_html):
        raise RuntimeError("blocked_page")
    follow_limit = max(6 if run_deeper else 3, 1)
    extra_pages: list[tuple[str, str, str]] = []
    for contact_url in find_contact_pages(homepage_html, seed_url, limit=follow_limit):
        if not is_allowed_url(contact_url, config.discovery_allowed_domains, config.discovery_blocked_domains):
            continue
        try:
            html, via = fetch_url_with_fallback(contact_url, config.discovery_user_agent, config.discovery_timeout_seconds)
        except Exception:
            continue
        extra_pages.append((contact_url, html, via))
    return {
        "seed_url": seed_url,
        "homepage_html": homepage_html,
        "homepage_via": homepage_via,
        "extra_pages": extra_pages,
    }


def _site_candidates(source: dict[str, object], page_bundle: dict[str, object], config) -> list[tuple[dict, str]]:
    seed_url = str(page_bundle["seed_url"])
    homepage_html = str(page_bundle["homepage_html"])
    homepage_via = str(page_bundle.get("homepage_via") or "http")
    extra_pages = list(page_bundle["extra_pages"])
    pages = [(seed_url, homepage_html, homepage_via)] + list(extra_pages)
    website_url = _website_root(seed_url)
    organization = extract_page_organization(homepage_html, seed_url) or _organization_from_domain(website_url)
    if _organization_needs_domain_fallback(organization):
        organization = _organization_from_domain(website_url)
    organization = _override_organization(seed_url, organization)
    combined_html = "\n".join(page_html for _, page_html, _ in pages)
    page_date = extract_page_date(combined_html)
    social_platforms = extract_social_platforms(combined_html)
    social_summary = _social_summary(social_platforms)

    candidates: list[tuple[dict, str]] = []
    seen_emails: set[str] = set()
    sanitized_user_agent = compact_whitespace(config.discovery_user_agent)
    for page_url, page_html, via in pages:
        points = extract_contact_points(page_html, page_url, organization=organization)
        if not points and via != "browser" and browser_available():
            try:
                browser_html = browser_fetch_url(page_url, sanitized_user_agent, config.discovery_timeout_seconds)
            except Exception:
                browser_html = ""
            if browser_html:
                browser_points = extract_contact_points(browser_html, page_url, organization=organization)
                if len(browser_points) > len(points):
                    page_html = browser_html
                    points = browser_points
        for point in sorted(points, key=lambda item: email_specificity_score(item.get("email", ""), item.get("contact_name", "")), reverse=True):
            email = (point.get("email") or "").strip().lower()
            if not email or email in seen_emails:
                continue
            seen_emails.add(email)
            evidence = (point.get("evidence_snippet") or "")[:500]
            if social_summary:
                evidence = f"{evidence} {social_summary}".strip()
            candidate = {
                "source_type": source["source_type"],
                "source_name": source["source_name"],
                "organization": organization or point.get("organization", ""),
                "contact_name": _clean_contact_name(point.get("contact_name", "")),
                "email": email,
                "domain": extract_domain(email),
                "category": SOURCE_TYPE_TO_CATEGORY.get(str(source["source_type"]), "unknown"),
                "subcategory": source["subcategory"],
                "source": "discovery_candidate",
                "source_url": page_url,
                "website_url": website_url,
                "website_label": _website_label(website_url, extract_domain(email)),
                "location": "",
                "notes": evidence,
                "missing_email": 0,
            }
            candidate_html = page_html
            if str(source["source_type"]) == "influencers" and page_date:
                candidate_html = f"{candidate_html}\n<time datetime='{page_date}'>{page_date}</time>"
            candidates.append((candidate, candidate_html))
    return candidates


def _store_candidate(
    conn: sqlite3.Connection,
    run_id: int,
    keyword: str,
    *,
    source_type: str,
    source_name: str,
    enriched: dict,
    confidence_score: int,
    auto_outcome: str,
    state: str,
    decision_reason: str,
    promoted_contact_id: int | None = None,
) -> int:
    now = utc_now_iso()
    website_url = (enriched.get("website_url") or enriched.get("source_url") or "").strip()
    website_key = base_domain(website_url) or (enriched.get("domain", "") or "").strip().lower()
    email_key = (enriched.get("email", "") or "").strip().lower()
    organization = enriched.get("organization", "")
    domain = enriched.get("domain", "")
    candidate_key = _candidate_identity_key(
        organization=organization,
        email=email_key,
        website_url=website_url,
        domain=domain,
    )
    exact_existing = conn.execute(
        """
        SELECT id, review_notes, created_at, state, decision, decision_reason, promoted_contact_id
        FROM discovery_candidates
        WHERE candidate_key = ?
        LIMIT 1
        """,
        (candidate_key,),
    ).fetchone()
    secondary_existing = None
    if exact_existing is None and (email_key or website_key):
        secondary_rows = conn.execute(
            """
            SELECT id, review_notes, created_at, state, decision, decision_reason, promoted_contact_id,
                   organization, source_url, website_url
            FROM discovery_candidates
            WHERE LOWER(COALESCE(email, '')) = ?
              AND LOWER(COALESCE(domain, '')) = ?
            ORDER BY id DESC
            """,
            (email_key, website_key),
        ).fetchall()
        if secondary_rows:
            def _secondary_rank(row: sqlite3.Row) -> tuple[int, int, int, int]:
                same_source_url = int((row["source_url"] or "").strip().lower() == (enriched.get("source_url", "") or "").strip().lower())
                same_website = int((row["website_url"] or "").strip().lower() == website_url.lower())
                same_org = int(normalize_organization(row["organization"]) == normalize_organization(organization))
                return (same_source_url, same_website, same_org, -int(row["id"]))

            secondary_existing = max(secondary_rows, key=_secondary_rank)
    existing = exact_existing or secondary_existing
    effective_state = _candidate_state_with_inheritance(
        conn,
        incoming_state=state,
        organization=organization,
        domain=domain or website_key,
        existing=existing,
    )
    if existing and str(existing["state"] or "").strip().lower() == "promoted":
        effective_state = "reviewed"
    effective_decision = _state_to_discovery_decision(effective_state)
    effective_reason = decision_reason
    effective_promoted_contact_id = promoted_contact_id
    if existing:
        if _state_rank(existing["state"]) > _state_rank(state):
            effective_reason = existing["decision_reason"] or effective_reason
            effective_promoted_contact_id = existing["promoted_contact_id"] or effective_promoted_contact_id
    related = _related_processed_candidate(conn, organization=organization, domain=domain or website_key, exclude_id=int(existing["id"]) if existing else None)
    if related and (
        _state_rank(related["state"]) > _state_rank(effective_state)
        or (
            str(related["state"]) == effective_state
            and _state_rank(related["state"]) >= _state_rank(state)
        )
    ):
        effective_state = str(related["state"])
        effective_decision = _state_to_discovery_decision(effective_state)
        effective_reason = str(related["decision_reason"] or effective_reason)
        effective_promoted_contact_id = int(related["promoted_contact_id"]) if related["promoted_contact_id"] else effective_promoted_contact_id
    values = (
        run_id,
        candidate_key,
        keyword,
        source_type,
        source_name,
        organization,
        enriched.get("contact_name", ""),
        enriched.get("email", ""),
        domain,
        enriched.get("category", ""),
        enriched.get("subcategory", ""),
        enriched.get("source_url", ""),
        website_url,
        enriched.get("website_label", _website_label(website_url, enriched.get("domain", ""))),
        (enriched.get("notes", "") or "")[:500],
        confidence_score,
        auto_outcome,
        effective_decision,
        effective_reason,
        effective_state,
        existing["review_notes"] if existing else "",
        now,
        effective_promoted_contact_id,
        existing["created_at"] if existing else now,
        now,
    )
    if existing:
        conn.execute(
            """
            UPDATE discovery_candidates
            SET run_id = ?, candidate_key = ?, keyword = ?, source_type = ?, source_name = ?, organization = ?, contact_name = ?,
                email = ?, domain = ?, category = ?, subcategory = ?, source_url = ?, website_url = ?, website_label = ?,
                evidence_snippet = ?, confidence_score = ?, auto_outcome = ?, decision = ?, decision_reason = ?, state = ?,
                review_notes = ?, last_seen_at = ?, promoted_contact_id = ?, updated_at = ?
            WHERE id = ?
            """,
            values[:-2] + (values[-1], existing["id"]),
        )
        return int(existing["id"])
    try:
        cursor = conn.execute(
            """
            INSERT INTO discovery_candidates (
                run_id, candidate_key, keyword, source_type, source_name, organization, contact_name, email, domain, category,
                subcategory, source_url, website_url, website_label, evidence_snippet, confidence_score, auto_outcome, decision,
                decision_reason, state, review_notes, last_seen_at, promoted_contact_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )
        return int(cursor.lastrowid)
    except sqlite3.IntegrityError:
        conflict_existing = conn.execute(
            """
            SELECT id, review_notes, created_at, state, decision, decision_reason, promoted_contact_id
            FROM discovery_candidates
            WHERE candidate_key = ?
            LIMIT 1
            """,
            (candidate_key,),
        ).fetchone()
        if conflict_existing is None:
            raise
        conn.execute(
            """
            UPDATE discovery_candidates
            SET run_id = ?, candidate_key = ?, keyword = ?, source_type = ?, source_name = ?, organization = ?, contact_name = ?,
                email = ?, domain = ?, category = ?, subcategory = ?, source_url = ?, website_url = ?, website_label = ?,
                evidence_snippet = ?, confidence_score = ?, auto_outcome = ?, decision = ?, decision_reason = ?, state = ?,
                review_notes = ?, last_seen_at = ?, promoted_contact_id = ?, updated_at = ?
            WHERE id = ?
            """,
            values[:-2] + (values[-1], int(conflict_existing["id"])),
        )
        return int(conflict_existing["id"])


def _state_rank(state: str | None) -> int:
    ranks = {
        "pending": 10,
        "researching": 20,
        "shortlist": 30,
        "ready_to_promote": 35,
        "retry_later": 40,
        "reviewed_keep": 45,
        "reviewed": 50,
        "reviewed_skip": 55,
        "junk": 60,
        "suppressed": 65,
        "promoted": 70,
    }
    return ranks.get((state or "").strip().lower(), 0)


def _state_to_discovery_decision(state: str) -> str:
    mapping = {
        "pending": "pending",
        "researching": "pending",
        "shortlist": "shortlist",
        "ready_to_promote": "shortlist",
        "retry_later": "deferred",
        "reviewed_keep": "reviewed",
        "reviewed": "reviewed",
        "reviewed_skip": "reviewed",
        "junk": "rejected",
        "suppressed": "rejected",
        "promoted": "promoted",
    }
    return mapping.get((state or "").strip().lower(), "pending")


def _effective_discovery_state(row: dict[str, object]) -> str:
    raw_state = str(row.get("state") or "").strip().lower()
    if raw_state:
        return raw_state
    raw_decision = str(row.get("decision") or "").strip().lower()
    if raw_decision == "shortlist":
        return "shortlist"
    if raw_decision == "deferred":
        return "retry_later"
    if raw_decision == "reviewed":
        return "reviewed"
    if raw_decision in {"rejected", "discarded"}:
        return "junk"
    if raw_decision == "promoted":
        return "promoted"
    return "pending"


def _candidate_org_key(organization: str, domain: str, website_url: str) -> str:
    normalized_org = normalize_organization(organization)
    if normalized_org:
        return normalized_org
    normalized_domain = (domain or "").strip().lower()
    if normalized_domain:
        return normalized_domain
    return base_domain(website_url) or ""


def _increment_discovery_llm_budget(conn: sqlite3.Connection, *, current_day: date | None = None) -> None:
    today = (current_day or datetime.now(UTC).date()).isoformat()
    sync_name = f"{DISCOVERY_LLM_BUDGET_PREFIX}:{today}"
    row = conn.execute(
        "SELECT last_uid FROM sync_state WHERE sync_name = ?",
        (sync_name,),
    ).fetchone()
    used = int(row["last_uid"] or 0) if row and row["last_uid"] else 0
    conn.execute(
        """
        INSERT INTO sync_state (sync_name, last_uid, last_run_at)
        VALUES (?, ?, ?)
        ON CONFLICT(sync_name) DO UPDATE SET last_uid = excluded.last_uid, last_run_at = excluded.last_run_at
        """,
        (sync_name, str(used + 1), utc_now_iso()),
    )
    conn.commit()


def _candidate_state_with_inheritance(
    conn: sqlite3.Connection,
    *,
    incoming_state: str,
    organization: str,
    domain: str,
    existing: sqlite3.Row | None,
) -> str:
    candidate_state = (incoming_state or "pending").strip().lower() or "pending"
    if existing and _state_rank(existing["state"]) > _state_rank(candidate_state):
        candidate_state = str(existing["state"])
    related = _related_processed_candidate(conn, organization=organization, domain=domain, exclude_id=int(existing["id"]) if existing else None)
    if related and _state_rank(related["state"]) > _state_rank(candidate_state):
        candidate_state = str(related["state"])
    return candidate_state


def _related_processed_candidate(
    conn: sqlite3.Connection,
    *,
    organization: str,
    domain: str,
    exclude_id: int | None = None,
) -> sqlite3.Row | None:
    organization_key = normalize_organization(organization)
    domain_key = (domain or "").strip().lower()
    if not organization_key and not domain_key:
        return None
    rows = conn.execute(
        """
        SELECT id, organization, domain, state, decision_reason, promoted_contact_id
        FROM discovery_candidates
        WHERE state IN ('reviewed', 'reviewed_keep', 'reviewed_skip', 'junk', 'suppressed', 'promoted')
        """
    ).fetchall()
    best: sqlite3.Row | None = None
    best_rank = -1
    for row in rows:
        row_id = int(row["id"])
        if exclude_id is not None and row_id == exclude_id:
            continue
        same_org = organization_key and normalize_organization(row["organization"]) == organization_key
        same_domain = domain_key and (row["domain"] or "").strip().lower() == domain_key and (same_org or not organization_key)
        if not (same_domain or same_org):
            continue
        state = str(row["state"])
        inherited_state = "reviewed" if state == "promoted" else state
        rank = _state_rank(inherited_state)
        if rank > best_rank:
            best_rank = rank
            if inherited_state == state:
                best = row
            else:
                best = {
                    "id": row_id,
                    "organization": row["organization"],
                    "domain": row["domain"],
                    "state": inherited_state,
                    "decision_reason": "Organization already promoted into the outreach pipeline; sibling lead archived from the active queue",
                    "promoted_contact_id": row["promoted_contact_id"],
                }
    return best


def _candidate_confidence(enriched: dict, source_type: str) -> int:
    score = 40
    if enriched.get("organization"):
        score += 15
    if enriched.get("email"):
        score += 20
    if enriched.get("contact_name"):
        score += 8
    if enriched.get("priority_score", 0) >= 65:
        score += 10
    if source_type == "influencers":
        score += 5
    notes_blob = (enriched.get("notes") or "").lower()
    if any(token in notes_blob for token in ("social signals:", "instagram", "tiktok", "youtube")) and source_type in {"influencers", "educators"}:
        score += 5
    return min(score, 100)


def _social_summary(platforms: list[str]) -> str:
    if not platforms:
        return ""
    labels = [platform.title() for platform in platforms]
    return f"Social signals: {', '.join(labels)}."


def _manual_review_candidate(source: dict[str, object], page_bundle: dict[str, object]) -> dict[str, str] | None:
    seed_url = str(page_bundle["seed_url"])
    homepage_html = str(page_bundle["homepage_html"])
    extra_pages = list(page_bundle["extra_pages"])
    pages = [(seed_url, homepage_html)] + [(url, html) for url, html, _ in extra_pages]
    combined_html = "\n".join(page_html for _, page_html in pages)
    social_summary = _social_summary(extract_social_platforms(combined_html))
    website_url = _website_root(seed_url)
    organization = extract_page_organization(homepage_html, seed_url) or _organization_from_domain(website_url)
    organization = _override_organization(seed_url, organization)
    for page_url, page_html in pages:
        if page_has_protected_email_signal(page_html):
            note = "Protected email detected on source page. Review manually."
            if social_summary:
                note = f"{note} {social_summary}"
            return {
                "source_type": source["source_type"],
                "source_name": source["source_name"],
                "organization": organization,
                "contact_name": "",
                "email": "",
                "domain": base_domain(website_url),
                "category": SOURCE_TYPE_TO_CATEGORY.get(str(source["source_type"]), "unknown"),
                "subcategory": source["subcategory"],
                "source": "discovery_candidate",
                "source_url": page_url,
                "website_url": website_url,
                "website_label": _website_label(website_url, base_domain(website_url)),
                "location": "",
                "notes": note,
                "missing_email": 1,
            }
        if str(source["source_type"]) in {"educators", "influencers", "museums"} and page_has_contact_context(page_html, page_url):
            note = "Contact form or contact page detected. Extract email manually."
            if social_summary:
                note = f"{note} {social_summary}"
            return {
                "source_type": source["source_type"],
                "source_name": source["source_name"],
                "organization": organization,
                "contact_name": "",
                "email": "",
                "domain": base_domain(website_url),
                "category": SOURCE_TYPE_TO_CATEGORY.get(str(source["source_type"]), "unknown"),
                "subcategory": source["subcategory"],
                "source": "discovery_candidate",
                "source_url": page_url,
                "website_url": website_url,
                "website_label": _website_label(website_url, base_domain(website_url)),
                "location": "",
                "notes": note,
                "missing_email": 1,
            }
    return None


def _website_label(url: str, domain: str = "") -> str:
    hostname = urlparse(url).hostname or ""
    hostname = hostname.replace("www.", "")
    return hostname or domain or "website"


def _website_root(url: str) -> str:
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return url
    return f"{parsed.scheme}://{parsed.netloc}/"


def _organization_from_domain(url: str) -> str:
    domain = base_domain(url)
    if not domain:
        return ""
    core = domain.split(".")[0].replace("-", " ").replace("_", " ").strip()
    return " ".join(part.capitalize() for part in core.split())


def _organization_needs_domain_fallback(organization: str) -> bool:
    lowered = compact_whitespace(organization or "").strip().lower()
    if not lowered:
        return True
    if lowered in {"breadcrumb", "email", "contact"}:
        return True
    blocked_fragments = (
        "checking your browser",
        "404 uh oh",
        "just a moment",
        "access denied",
        "error 10",
        "temporarily unavailable",
        "verify you are human",
        "captcha",
        "oops! looks like this page no longer exists",
        "there was a problem providing the content you requested",
        "get in touch with us",
        "how to reach us",
        "verification code",
        "we'd love to hear from you!",
        "you are leaving naf.org",
        "core program",
        "email:",
        "office location",
    )
    return any(fragment in lowered for fragment in blocked_fragments)


def _override_organization(url: str, organization: str) -> str:
    hostname = (urlparse(url).hostname or "").lower()
    if hostname in ORGANIZATION_OVERRIDES:
        return ORGANIZATION_OVERRIDES[hostname]
    lowered = (organization or "").strip().lower()
    if lowered in {"guest comments", "contact us", "email", "breadcrumb", "online casino canada", "get in touch", "add title for each hero banner", "biggest movers", "february 2026", "media file"}:
        return ORGANIZATION_OVERRIDES.get(hostname, organization)
    return organization


def _clean_contact_name(contact_name: str) -> str:
    cleaned = compact_whitespace(contact_name or "")
    if not cleaned:
        return ""
    lowered = cleaned.lower()
    if "@" in cleaned or " phone" in lowered or "learn more" in lowered:
        return ""
    if lowered in {"contact us author", "customer service (email)", "guest comments"}:
        return ""
    if len(cleaned) > 80:
        return ""
    return cleaned
