from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable
from urllib.parse import urlparse


@dataclass(frozen=True, slots=True)
class CuratedSource:
    key: str
    source_type: str
    source_name: str
    subcategory: str
    seed_urls: tuple[str, ...]
    description: str


CURATED_SOURCES: tuple[CuratedSource, ...] = (
    CuratedSource(
        key="science_museums_curated",
        source_type="museums",
        source_name="Science Museums Curated",
        subcategory="science_museum",
        seed_urls=(
            "https://www.thinkeryaustin.org/contact-us/",
            "https://www.fortworthmuseum.org/contact/",
            "https://www.calacademy.org/contact-us",
            "https://fi.edu/en/about/contact-us",
            "https://www.sciencemuseumok.org/contact/",
            "https://www.omsi.edu/contact",
            "https://www.bishopmuseum.org/contact/",
            "https://www.tcmuseum.org/contact/",
            "https://www.bricksmuseum.org/contact",
            "https://www.museumofdiscovery.org/contact/",
            "https://www.mosi.org/contact/",
            "https://www.azscience.org/experience/contact-us/",
            "https://pacificsciencecenter.org/contact/",
            "https://www.pleasetouchmuseum.org/contact-us/",
            "https://lawrencehallofscience.org/about/contact/",
            "https://www.adventuresci.org/about-us/",
            "https://www.sciowa.org/about-sci/",
            "https://www.lsc.org/about-us",
            "https://thebakken.org/contact-us",
            "https://chabotspace.org/about/contact/",
            "https://mods.org/about-mods/",
            "https://www.kohlchildrensmuseum.org/contact-us/",
            "https://visitmosac.org/contact/",
            "https://greatscience.com/about/contact-us",
            "https://www.discoverycube.org/los-angeles/contactus/",
        ),
        description="Curated science-museum contact and about pages.",
    ),
    CuratedSource(
        key="oil_gas_publications_curated",
        source_type="publications",
        source_name="Oil & Gas Publications Curated",
        subcategory="oil_gas_publication",
        seed_urls=(
            "https://www.worldoil.com/contact-us",
            "https://www.pipeline-journal.net/contact",
            "https://www.offshore-mag.com/contact-us",
            "https://jpt.spe.org/contact-us",
            "https://www.ogj.com/contact-us",
            "https://tankstorage.com/contact-us/",
            "https://www.hydrocarbonprocessing.com/pages/forms/contact-us",
            "https://www.naturalgasintel.com/contact-us/",
            "https://www.rigzone.com/contactform.asp",
            "https://www.bicmagazine.com/Advertise/contact",
            "https://pgjonline.com/pages/about-pipeline-gas-journal",
            "https://www.worldpipelines.com/contact/",
            "https://www.hydrocarbonengineering.com/contact/",
            "https://www.oilfieldtechnology.com/contact/",
            "https://www.aogr.com/media-center/media-file",
        ),
        description="Known oil, gas, and downstream publication contact pages.",
    ),
    CuratedSource(
        key="stem_creator_sites",
        source_type="influencers",
        source_name="STEM Creator Sites",
        subcategory="stem_influencer",
        seed_urls=(
            "https://www.generationgenius.com/",
            "https://www.notimeforflashcards.com/",
            "https://www.kitchencounterchronicle.com/",
            "https://www.science-sparks.com/",
            "https://buggyandbuddy.com/",
            "https://thehomeschoolscientist.com/",
            "https://babbledabbledo.com/",
            "https://handsonaswegrow.com/",
            "https://www.mombrite.com/",
            "https://www.preschoolsteam.com/",
            "https://www.sciencekiddo.com/",
            "https://www.stemactivitiesforkids.com/contact/",
            "https://steamosaurus.com/",
            "https://scienceshowforkids.com/science-for-school-kids",
            "https://funlearningforkids.com/contact/",
            "https://shop.funlearningforkids.com/pages/contact",
            "https://www.steampoweredfamily.com/about/",
            "https://mysteryscience.com/contact.html",
            "https://leftbraincraftbrain.com/contact/",
            "https://team-cartwright.com/contact-me/",
            "https://www.stemteachersclub.com/contact",
            "https://www.kiddiescience.org/contact-us.html",
        ),
        description="Owned STEM creator sites with contact or newsletter pages.",
    ),
    CuratedSource(
        key="stem_educator_platforms",
        source_type="educators",
        source_name="STEM Educator Platforms",
        subcategory="education",
        seed_urls=(
            "https://www.sciencefriday.com/contact/",
            "https://www.clubscikidzmd.com/contact-us",
            "https://www.brainchildmag.com/contact-us/",
            "https://www.kidsdiscover.com/contact-us/",
            "https://www.scientificamerican.com/page/contact-us/",
            "https://www.teachengineering.org/about/sponsors",
            "https://www.tynker.com/contact",
            "https://www.snexplores.org/about-us",
            "https://www.need.org/",
            "https://www.teachhub.com/",
            "https://www.generationgenius.com/",
            "https://www.littlebinsforlittlehands.com/",
            "https://www.brainpop.com/contact/",
            "https://www.seattleschild.com/contact-us/",
            "https://www.nasa.gov/learning-resources/contact-us/",
            "https://successfulstemeducation.org/about/contact-us",
            "https://stemeducationnetwork.org/",
            "https://steamacademies.org/",
            "https://www.cstem.org/contact-us/",
            "https://www.stemed.org/get-involved",
            "https://www.tcstem.org/connect-with-us",
            "https://www.science-kids.org/contact",
            "https://handsonaswegrow.com/",
            "https://www.howweelearn.com/contact/",
            "https://www.123homeschool4me.com/contact/",
            "https://babbledabbledo.com/",
            "https://stemday4kids.org/",
            "https://www.stemactivitiesforkids.com/contact/",
            "https://www.sciencefun.org/contact/",
            "https://www.steampoweredfamily.com/contact/",
            "https://steamosaurus.com/",
            "https://scienceshowforkids.com/science-for-school-kids",
            "https://nau.edu/department-of-stem-education/contact-us/",
            "https://stem.northeastern.edu/contact/contact_info/",
            "https://steminstitute.org/contact-us-1",
            "https://funlearningforkids.com/contact/",
            "https://shop.funlearningforkids.com/pages/contact",
            "https://www.preschoolsteam.com/",
            "https://www.steampoweredfamily.com/about/",
            "https://buggyandbuddy.com/contact/",
            "https://mysteryscience.com/contact.html",
            "https://teachstemglobal.org/contact",
            "https://edu.creatorcamp.org/contact-us",
            "https://stemforkids.info/contact/",
            "https://leftbraincraftbrain.com/contact/",
            "https://team-cartwright.com/contact-me/",
            "https://www.stemteachersclub.com/contact",
            "https://www.kiddiescience.org/contact-us.html",
        ),
        description="Education and science-learning platforms with direct contact emails.",
    ),
    CuratedSource(
        key="oil_gas_advocacy_groups",
        source_type="advocacy",
        source_name="Oil & Gas Advocacy Groups",
        subcategory="oil_gas_advocacy",
        seed_urls=(
            "https://www.ipaa.org/contact/",
            "https://www.energyworkforce.org/contact-us/",
            "https://www.ndoil.org/contact/",
            "https://www.usoga.org/contact",
            "https://www.wspa.org/about/contact/",
            "https://www.consumerenergyalliance.org/contact/",
            "https://axpc.org/contact/",
            "https://www.noia.org/contact-us/",
            "https://www.kioga.org/contact/",
            "https://www.kyoilgas.org/",
            "https://www.ipanm.org/contact-us/",
            "https://www.aoga.org/contact-us/",
            "https://pawyo.org/staff/",
            "https://www.txoga.org/about-us/txoga-staff/",
            "https://www.lmoga.com/about-us/contact-us",
            "https://www.okoga.com/",
            "https://www.texasalliance.org/contact",
            "https://www.nmoga.org/",
            "https://www.coga.org/contact/",
            "https://www.indianaoga.org/contact.html",
            "https://www.vaoilandgas.com/",
            "https://www.westernenergyalliance.org/",
            "https://www.usea.org/contact/",
            "https://www.ogwausa.com/",
            "https://www.naro-us.org/contact-us/",
        ),
        description="Petroleum associations, producer groups, and pro-energy industry organizations.",
    ),
    CuratedSource(
        key="government_energy_offices",
        source_type="government",
        source_name="Government Energy Offices",
        subcategory="government_energy",
        seed_urls=(
            "https://www.emnrd.nm.gov/ocd/contact/",
            "https://www.eia.gov/about/contact/",
            "https://www.nasa.gov/learning-resources/contact-us/",
            "https://dep.wv.gov/oil-and-gas/Pages/default.aspx",
            "https://www.dmr.nd.gov/oilgas/",
            "https://oilandgas.ohiodnr.gov/",
            "https://oklahoma.gov/occ/divisions/oil-gas.html",
            "https://www.kcc.ks.gov/oil-gas",
            "https://www.boem.gov/about-boem/contact-us",
            "https://www.blm.gov/programs/energy-and-minerals/oil-and-gas",
            "https://www.rrc.texas.gov/about-us/contact-us/",
            "https://www.rrc.texas.gov/oil-and-gas/",
            "https://www.energy.ca.gov/about/contact-us",
            "https://ecmc.state.co.us/#contact",
            "https://dnr.mo.gov/land-geology/oil-gas",
            "https://ogcc.idaho.gov/",
        ),
        description="Public energy, oil and gas, and technical education offices with published staff emails.",
    ),
)


def discovery_sources() -> list[dict[str, str]]:
    return [
        {
            "key": source.key,
            "source_type": source.source_type,
            "source_name": source.source_name,
            "subcategory": source.subcategory,
            "description": source.description,
            "seed_count": str(len(source.seed_urls)),
        }
        for source in CURATED_SOURCES
    ]


def get_curated_sources(source_type: str | None = None, source_name: str | None = None) -> list[CuratedSource]:
    rows = list(CURATED_SOURCES)
    if source_type:
        wanted = source_type.strip().lower()
        rows = [row for row in rows if row.source_type == wanted]
    if source_name:
        wanted = source_name.strip().lower()
        rows = [row for row in rows if row.key == wanted or row.source_name.lower() == wanted]
    return rows


def manual_seed_source(source_type: str, seed_lines: Iterable[str]) -> CuratedSource | None:
    cleaned = tuple(_normalize_seed(line) for line in seed_lines if _normalize_seed(line))
    if not cleaned:
        return None
    subcategory = {
        "museums": "science_museum",
        "publications": "oil_gas_publication",
        "influencers": "stem_influencer",
        "educators": "education",
        "advocacy": "oil_gas_advocacy",
        "government": "government_energy",
    }.get(source_type.strip().lower(), "unknown")
    return CuratedSource(
        key=f"manual_{source_type.strip().lower()}",
        source_type=source_type.strip().lower(),
        source_name=f"Manual {source_type.strip().title()} Seeds",
        subcategory=subcategory,
        seed_urls=cleaned,
        description="Manual discovery seed URLs entered from the UI or CLI.",
    )


def _normalize_seed(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = f"https://{text}"
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return text
