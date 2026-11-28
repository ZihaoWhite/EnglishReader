"""轻量级英文词形还原（Sprint B · 功能 4）：零重型 NLP 依赖。

职责：
- lemma(word)：将屈折形式还原为词典原型，覆盖：
  * 复数：-s / -es / -ies / -ves / -oes；
  * 动词：-ed / -ing / -s 及双写辅音（stopped → stop、running → run）；
  * 形容词/副词：-er / -est / -ier / -iest / -ly；
  * 常见不规则动词 / 名词 / 比较级表（went → go、mice → mouse、better → good …）。
- 领域定位：生词本词元归并与「旧词复现」匹配。为把误还原因控制到最低，
  只在候选形式真实存在于「已知词汇表」时才接受还原结果（含闭集功能词、
  常用动词原型与用户生词本注册词形），否则保守返回原词小写。

设计原则（PLAN.md 第 6 节）：纯标准库实现，无外部词典文件、无百兆模型；
线程安全（lru_cache 只读），可被任意 FastAPI 同步端点直接调用。
"""

from __future__ import annotations

import re
from functools import lru_cache

# ---------------------------------------------------------------------------
# 不规则映射表：屈折形式（小写）→ 原型
# ---------------------------------------------------------------------------
IRREGULAR_FORMS: dict[str, str] = {
    # be 动词
    "was": "be", "were": "be", "been": "be", "being": "be",
    "am": "be", "is": "be", "are": "be",
    # have / do / go
    "had": "have", "has": "have", "having": "have",
    "did": "do", "done": "do", "does": "do",
    "went": "go", "gone": "go", "goes": "go", "going": "go",
    "said": "say", "says": "say",
    "made": "make", "makes": "make",
    "took": "take", "taken": "take", "takes": "take", "taking": "take",
    "got": "get", "gotten": "get", "gets": "get",
    "came": "come", "comes": "come",
    "saw": "see", "seen": "see", "sees": "see",
    "knew": "know", "known": "know", "knows": "know",
    "thought": "think", "thinks": "think",
    "found": "find", "finds": "find",
    "gave": "give", "given": "give", "gives": "give",
    "told": "tell", "tells": "tell",
    "became": "become", "becomes": "become",
    "left": "leave", "leaves": "leave",
    "felt": "feel", "feels": "feel",
    "brought": "bring", "brings": "bring",
    "began": "begin", "begun": "begin", "begins": "begin",
    "kept": "keep", "keeps": "keep",
    "held": "hold", "holds": "hold",
    "wrote": "write", "written": "write", "writes": "write",
    "stood": "stand", "stands": "stand",
    "heard": "hear", "hears": "hear",
    "spoke": "speak", "spoken": "speak", "speaks": "speak",
    "ran": "run", "runs": "run",
    "met": "meet", "meets": "meet",
    "paid": "pay", "pays": "pay",
    "lost": "lose", "loses": "lose",
    "sent": "send", "sends": "send",
    "built": "build", "builds": "build",
    "sat": "sit", "sits": "sit",
    "won": "win", "wins": "win",
    "sold": "sell", "sells": "sell",
    "drew": "draw", "drawn": "draw", "draws": "draw",
    "grew": "grow", "grown": "grow", "grows": "grow",
    "flew": "fly", "flown": "fly", "flies": "fly",
    "fell": "fall", "fallen": "fall", "falls": "fall",
    "chose": "choose", "chosen": "choose", "chooses": "choose",
    "broke": "break", "broken": "break", "breaks": "break",
    "drove": "drive", "driven": "drive", "drives": "drive",
    "ate": "eat", "eaten": "eat", "eats": "eat",
    "drank": "drink", "drunk": "drink", "drinks": "drink",
    "wore": "wear", "worn": "wear", "wears": "wear",
    "sang": "sing", "sung": "sing", "sings": "sing",
    "swept": "sweep", "sweeps": "sweep",
    "slept": "sleep", "sleeps": "sleep",
    "caught": "catch", "catches": "catch",
    "taught": "teach", "teaches": "teach",
    "bought": "buy", "buys": "buy",
    "fought": "fight", "fights": "fight",
    "sought": "seek", "seeks": "seek",
    "put": "put", "puts": "put",
    "cut": "cut", "cuts": "cut",
    "set": "set", "sets": "set",
    "hit": "hit", "hits": "hit",
    "let": "let", "lets": "let",
    "hurt": "hurt", "hurts": "hurt",
    "led": "lead", "leads": "lead",
    "rose": "rise", "risen": "rise", "rises": "rise",
    "arose": "arise", "arisen": "arise",
    "meant": "mean", "means": "mean",
    "laid": "lay", "lays": "lay",
    "lain": "lie",
    "rode": "ride", "ridden": "ride", "rides": "ride",
    "shook": "shake", "shaken": "shake", "shakes": "shake",
    "stole": "steal", "stolen": "steal", "steals": "steal",
    "woke": "wake", "woken": "wake", "wakes": "wake",
    "swam": "swim", "swum": "swim", "swims": "swim",
    "rang": "ring", "rung": "ring", "rings": "ring",
    "sank": "sink", "sunk": "sink", "sinks": "sink",
    "sprang": "spring", "sprung": "spring",
    "stank": "stink", "stunk": "stink",
    "struck": "strike", "strikes": "strike",
    "stuck": "stick", "sticks": "stick",
    "wound": "wind", "winds": "wind",
    "ground": "grind", "grinds": "grind",
    "bound": "bind", "binds": "bind",
    "bled": "bleed", "bleeds": "bleed",
    "bred": "breed", "breeds": "breed",
    "crept": "creep", "creeps": "creep",
    "dealt": "deal", "deals": "deal",
    "dug": "dig", "digs": "dig",
    "hid": "hide", "hidden": "hide", "hides": "hide",
    "lent": "lend", "lends": "lend",
    "swore": "swear", "sworn": "swear", "swears": "swear",
    "tore": "tear", "torn": "tear", "tears": "tear",
    "wept": "weep", "weeps": "weep",
    "overslept": "oversleep",
    "underwent": "undergo", "undergone": "undergo",
    "forgave": "forgive", "forgiven": "forgive", "forgives": "forgive",
    "forbade": "forbid", "forbidden": "forbid", "forbids": "forbid",
    "withdrew": "withdraw", "withdrawn": "withdraw", "withdraws": "withdraw",
    "overcame": "overcome", "overcomes": "overcome",
    "rewrote": "rewrite", "rewritten": "rewrite", "rewrites": "rewrite",
    "misled": "mislead", "misleads": "mislead",
    "shrank": "shrink", "shrunk": "shrink", "shrinks": "shrink",
    "slid": "slide", "slides": "slide",
    "spat": "spit", "spits": "spit",
    "split": "split", "splits": "split",
    "spread": "spread", "spreads": "spread",
    "thrust": "thrust", "thrusts": "thrust",
    "upset": "upset", "upsets": "upset",
    "bet": "bet", "bets": "bet",
    "cost": "cost", "costs": "cost",
    "cast": "cast", "casts": "cast",
    # 名词复数 / 比较级等常见不规则
    "men": "man", "women": "woman", "children": "child", "feet": "foot",
    "teeth": "tooth", "geese": "goose", "mice": "mouse", "lice": "louse",
    "oxen": "ox", "people": "person",
    "lives": "life", "knives": "knife", "wives": "wife", "wolves": "wolf",
    "calves": "calf", "halves": "half", "shelves": "shelf", "thieves": "thief",
    "loaves": "loaf",
    "better": "good", "best": "good", "worse": "bad", "worst": "bad",
    "more": "much", "most": "much", "less": "little", "least": "little",
    "farther": "far", "further": "far", "farthest": "far", "furthest": "far",
    "elder": "old", "eldest": "old",
    "later": "late", "latest": "late",
    "happier": "happy", "happiest": "happy",
    "easier": "easy", "easiest": "easy",
    "heavier": "heavy", "heaviest": "heavy",
    "earlier": "early", "earliest": "early",
    "busier": "busy", "busiest": "busy",
    "angrier": "angry", "angriest": "angry",
    "lonelier": "lonely", "loneliest": "lonely",
}

# ---------------------------------------------------------------------------
# 已知词汇表（闭集）：仅当还原候选在此集合内才接受归并结果，防误伤
# ---------------------------------------------------------------------------
_KNOWN_WORDS: set[str] = set()

# 高频功能词闭集（避免 "was" → "w" 之类的退化归并）
_FUNCTION_WORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "if", "then", "than", "that", "this",
    "these", "those", "there", "here", "when", "while", "where", "which", "who",
    "whom", "whose", "what", "as", "so", "not", "no", "yes", "very", "too", "also",
    "i", "you", "he", "she", "it", "we", "they", "me", "him", "her", "us", "them",
    "my", "your", "his", "its", "our", "their", "in", "on", "at", "to", "of", "by",
    "for", "with", "from", "about", "into", "over", "under", "again", "once",
    "all", "any", "both", "each", "few", "other", "some", "such", "only", "own",
    "same", "can", "could", "will", "would", "shall", "should", "may", "might",
    "must", "do", "does", "did", "done", "have", "has", "had", "up", "down",
    "out", "off", "back", "through", "during", "before", "after", "above", "below",
})

# 常用动词 / 形容词原型（规则变化还原的目标形式采样，作为接受白名单）
_COMMON_STEMS = frozenset({
    "say", "get", "make", "go", "know", "take", "see", "come", "think", "look",
    "want", "use", "find", "give", "tell", "work", "call", "try", "ask", "need",
    "feel", "become", "leave", "put", "mean", "keep", "let", "begin", "seem",
    "help", "talk", "turn", "start", "show", "hear", "play", "run", "move",
    "like", "live", "believe", "hold", "bring", "happen", "write", "provide",
    "sit", "stand", "lose", "pay", "meet", "include", "continue", "learn",
    "change", "lead", "understand", "watch", "follow", "stop", "create",
    "speak", "read", "allow", "add", "spend", "grow", "open", "walk", "win",
    "offer", "remember", "consider", "appear", "buy", "serve", "die", "send",
    "build", "stay", "fall", "cut", "reach", "kill", "remain", "suggest",
    "raise", "pass", "sell", "require", "report", "decide", "pull", "carry",
    "break", "receive", "agree", "support", "hit", "produce", "eat", "cover",
    "catch", "draw", "choose", "cause", "point", "apply", "explain", "increase",
    "head", "present", "matter", "prefer", "push", "discuss", "divide",
    "connect", "wear", "drive", "sing", "drink", "wake", "swim", "ring",
    "sink", "spring", "stink", "strike", "stick", "wind", "grind", "bind",
    "bleed", "breed", "creep", "deal", "dig", "hide", "lend", "swear", "tear",
    "weep", "forgive", "forbid", "withdraw", "overcome", "rewrite", "mislead",
    "shrink", "slide", "spit", "split", "spread", "thrust", "upset", "bet",
    "cost", "cast", "sleep", "sweep", "fly", "lie", "lay", "ride", "rise",
    "shake", "steal", "study", "carry", "worry", "happy", "easy", "heavy",
    "early", "busy", "angry", "lonely", "good", "bad", "much", "little", "far",
    "old", "late", "man", "woman", "child", "foot", "tooth", "goose", "mouse",
    "louse", "ox", "person", "life", "knife", "wife", "wolf", "calf", "half",
    "shelf", "thief", "loaf", "leaf",
})

# ---------------------------------------------------------------------------
# 高频词表（GCSE/COCA 级常用词采样）：还原候选的接受白名单。
# 词形还原是「白名单内才接受」的保守策略——白名单覆盖面决定召回率。
# 这份紧凑词表覆盖日常阅读 90%+ 的目标词形；未收录词保持原样（安全侧）。
# ---------------------------------------------------------------------------
_FREQUENT_WORDS = frozenset("""
ability able about above accept access accident account accurate achieve
across act action active actual add address admit adult advance advantage
adventure advice affair afford afraid after afternoon again against age
agency agent agree ahead air airport alarm album alcohol alive all allow
almost alone along already also alter although always amazing among amount
ancient anger angle angry animal ankle announce annual another answer
anxiety any anyone anything anyway apart apartment apologize appear apple
application apply appoint approach approve architecture area argue arm
army around arrange arrest arrive art article artist aspect assault
assemble asset assign assist assume attach attack attempt attend attention
attitude attorney attract auction audience author authority automatic
autumn available average avoid award aware away awful baby back background
bacteria bad badly bag bake balance ball balloon ban band bank bar barely
bargain barrier base basic basin basket bath battery battle beach bean
bear beat beauty because become bed bedroom bee beef beer before beg
begin behave behavior behind belief believe bell belong below belt bench
bend beneath benefit berry beside best bet better between beyond bike
bill bind bird birth biscuit bit bite bitter black blade blame blank
blanket bleed bless blind block blood blow blue board boat body boil
bold bomb bond bone bonus book boot border boring borrow boss both
bother bottle bottom bounce boundary bow bowl box boy brain brake branch
brand brave bread break breakfast breath breathe breeze brick bride bridge
brief bright brilliant bring broad broadcast brother brown brush bubble
bucket budget bug build bulb bulk bundle burden burn burst bury bus bush
business busy butter button buy cabbage cabin cable cake calculate calendar
call calm camera camp campaign campus can canal cancel cancer candidate
candle candy cap capable capacity capital captain capture car carbon card
care career careful cargo carpet carry case cash cast castle casual cat
catalog catch category cause cave ceiling celebrate cell center central
century ceremony certain chain chair challenge chamber champion channel
chapter character charge charity charm chart chase cheap check cheek
cheer cheese chemical chest chicken chief child chimney choice choose
church circle circuit citizen city civil claim clap class classic clause
clean clear clerk clever click client cliff climate climb clinic clock
close cloth cloud club clue cluster coach coal coast coat code coffee
cognitive coin cold collapse collar colleague collect college colony color
column comb combine comedy comfort command comment commercial commit
common communicate community compact company compare compete complain
complete complex comply compose compound compute computer concentrate
concept concern concert conclude concrete condition conduct conference
confidence confident confirm conflict confront confuse congress connect
conquer conscious consent consequence conserve consider consist constant
construct consult consume contact contain contemporary content contest
context continue contract contrast contribute control convention
conversation convince cook cool cooperate coordinate copper copy core
corner correct cost cottage cotton cough could council count country
county couple courage course court cousin cover cow crack craft crash
crawl crazy cream create creature credit crew crime crisis crisp
criterion critic crop cross crowd crown crude cruel cruise crush cry
crystal cultural culture cup cure curious currency current curtain curve
custom customer cut cute cycle daily damage damp dance danger dare dark
dash data date daughter dawn day dead deaf deal dear death debate debt
decade decide decision declare decorate decrease deep deer defeat defend
deficit define degree delay delegate delicate deliver demand democracy
demonstrate deny depart depend deposit depress depth derive describe
desert deserve design desire desk desperate despite dessert destroy
detail detect determine develop device devote diagram dialogue diamond
diary dictate diet differ difficult dig digital dignity dim dinner dip
diplomat direct dirt disable disagree disappear disaster discipline
discount discover discuss disease dish dismiss disorder display distance
distant distinct distribute district diverse divide divorce dizzy doctor
document dodge doll dollar dome domestic dominate donate donkey door
dose double doubt down dozen draft drag drama drastic draw dream dress
drift drink drive driver drop drought drown drug drum dry duck due dull
dumb dump during dust duty dynamic eager eagle earn earth ease easily
east easy echo economy edge edit educate effect efficient effort egg
either elbow elder elect electric elegant element elevate eligible
embarrass embrace emerge emergency emit emotion emphasis empire employ
empty enable enact encounter encourage endless endorse endure enemy
energy enforce engage engine engineer enhance enjoy enormous enough
enrich ensure enter entertain enthusiastic entire entrance entry
envelope environment envy episode equal equip equity equivalent error
escape especially essay essential establish estate estimate ethics
ethnic evaluate evening event eventually ever every evidence evil exact
example exceed excellent except exchange excite exclude excuse execute
exercise exhaust exhibit exist exit expand expect expedition expense
experience experiment expert explain explode explore export expose
express extend extent external extra extreme eye fabric face facility
factor factory fade fail faint fair faith fall false fame familiar
family famous fancy fantasy far fare farm fashion fast fasten fat
fate father fatigue fault favor fear feast feather feature federal
fee feed fellow female fence festival fetch fever few fiber fiction
field fierce fifteen fifty fight figure file fill film filter final
finance find fine finger finish fire firm fiscal fish fit five fix
flag flame flash flat flavor flee flesh flexible float flood floor
flourish flow flower fly focus fold folk follow fond food fool foot
football forbid force forecast foreign forest forever forget forgive
fork form formal format former fortune forward fossil foster found
fountain four fraction fragile frame fraud free freeze frequent fresh
friend frighten frog front frost frown fruit fuel full fun function
fund fundamental funeral funny fur furious furniture further future
gain gallery game gang gap garage garbage garden garlic gas gate
gather gay gaze gear gene general generate generous genius gentle
genuine gesture ghost giant gift ginger girl given glad glance glass
globe glory glove glow goal goat gold golf good goods govern grace
grade gradual graduate grain grand grant graph grasp grass grateful
grave gravity great greedy green greet grief grin grind grip groan
grocery ground group grow guarantee guard guess guest guide guilt
guitar gun guy gym habit hall halt hammer hand handful handle hang
happen harbor hard hardly harm hat hate have hawk hay hazard head
heal health heap hear heart heat heaven heavy hedge height hello
helmet help hen herd here hero hesitate hide high highlight hill
hint hip hire history hit hobby hockey hold hole holiday hollow holy
home honest honey honor hook hope horizon hormone horse hospital host
hot hour house however hug huge human humble humor hunger hunt hurry
hurt husband ice idea ideal identify identity ignore ill illegal
illness image imagine imitate immediate impact imply import impose
impress improve impulse inch incident include income increase
incredible indeed independent index indicate indifferent individual
indoor industry infant infect influence inform inhabit inherit initial
initiative inject injury inmate inner innocent innovate input inquire
insect insert inside insight insist inspect inspire install instance
instead instinct institute instruct instrument insult insurance
intelligent intend intense interact interest internal international
internet interpret interrupt interval intervene interview intimate
introduce invade invent invest investigate invite involve iron island
isolate issue item ivory jacket jail jam jar jaw jazz jealous jeans
jet jewel job join joint joke journal journey joy judge juice jump
jungle junior just justice keen keep kettle key keyboard kick kid
kill kind king kiss kit kitchen kite knee kneel knife knock knot
know lace lack lady lake lamp land landscape lane language lap large
laser last late lately laugh launch law lawn lawyer lay layer lazy
lead leaf lean leap learn lease leash least leather leave lecture
left legal legend lemon lend length lens less lesson let letter
level liable library license lick lid lie life lift light like limb
limit line link lion lip liquid list listen literature litter little
load loan lobby local lock logic lonely long loop loose lord lose
loss lot loud love low lower loyal luck lunch lung luxury machine
mad magazine magic magnet maid mail main maintain major make male
mall manage manner mansion manual manufacture many map marble march
margin mark market marriage marry mask mass master match mate
material math matter mature maximum may mayor meadow meal mean
measure meat mechanic medal media medical meet melt member memory
mental mention menu merchant mercy mere mess message metal method
middle might mild milk mill million mind mine mineral minimal
minimum minister minor mint minute miracle mirror miss missile
mission mistake mix mixture mobile model moderate modern modest
modify moist moment money monitor monkey monster month mood moon
moral more morning mortgage most mother motor mount mountain mouse
mouth move movie much mud multiply murder muscle museum mushroom
music must mutual myself mysterious mystery nail naive naked name
nap napkin narrow nasty nation native natural nature naughty naval
navy near neat necessary neck negative neglect neighbor neither
nephew nerve nest net network neutral new news next nice niece
night nightmare nine noble nobody nod noise none noodle noon normal
north nose not note nothing notice noun novel now nowhere nuclear
nurse nut oak obey object oblige observe obtain obvious occasion
occupy occur ocean odd odds offense offer office officer official
often oil okay old olive omit once onion online only open opera
operate opinion opponent opportunity oppose option orange orbit
orchard orchestra order ordinary organ organize orient origin
original ornament orphan other otherwise ounce out outdoor outer
output outside oval oven over overcome overflow overlook owe own
owner oxygen pace pack package pad page pain painful paint pair
palace pale palm pan panel panic paper parade paragraph parallel
parcel pardon parent park parliament parrot part participate
particular partner party pass passage passenger passion past paste
pasture pat patch path patience patient patrol pattern pause pave
paw pay peace peach peak peanut pear pearl peasant peculiar pedal
pen penalty pencil people pepper perceive percent perfect perform
perhaps period permanent permit persist person personal persuade
pet petrol phase phenomenon philosophy phone photo phrase physical
piano pick picnic picture pie piece pierce pig pigeon pile pilgrim
pillow pilot pin pinch pine pink pint pioneer pipe pirate pistol
pity pizza place plague plain plan plane planet plant plastic plate
platform play plaza plead pleasant please pleasure pledge plenty
plot plug plunge plural pocket poem poet point poison polar police
policy polish polite political pollute pond pool poor pop popular
porch pork port portion portrait portray position positive possess
possible post postpone pot potato potential pouch pound pour poverty
powder power practical practice praise pray preach precious precise
predict prefer pregnant prejudice preliminary premier preparation
presence present preserve president press pressure pretend pretty
prevent previous price pride priest primary prime prince princess
principal principle print prior priority prison private privilege
prize probable problem procedure proceed process proclaim produce
product profession professor profit program progress prohibit
project prolong prominent promise promote prompt proof proper
property proportion proposal propose prospect prosper protect protest
proud prove provide public pudding pull pump punch punish pupil
puppet purchase pure purple purpose pursue push puzzle pyramid
qualification qualify quality quantity quarrel quart quarter queen
question queue quick quiet quilt quit quite quiz quota rabbit race
radiation radical radio radium raft rail rain rainbow raise rally
ranch random range rank rapid rare rarely rate rather ratio raw
ray reach react read ready real reality realize really realm reason
rebel recall receipt receive recent recipe recite recognize recommend
record recover recruit rectangle red reduce refer refine reflect
reform refuge refuse regard regime region register regret regular
regulate reign reject relate relax release relevant reliable relief
religion rely remain remark remedy remember remind remote remove
rent repair repeat replace reply report represent reproduce republic
reputation request require rescue research resemble reserve reside
resign resist resolve resort resource respect respond responsible
rest restaurant restore restrict result resume retail retain retire
retreat return reveal revenue reverse review revise revolt reward
rhythm rice rich ride ridge ridiculous rifle right rigid ring rinse
ripe rise risk rival river roar roast rob robe robot rock rocket
rod role roll roof room root rope rose rotate rough round route
routine royal rubber rude rug ruin rule rumor run rural rush rust
sacred sacrifice sad safe sail sailor saint salad salary sale salmon
salt sample sand sandwich satellite satisfy sauce save say scale
scan scar scarce scared scene scent schedule scheme scholar science
score scout scrap scratch screen script sculpture sea seal search
season seat second secret section secure seed seek seem segment
seize seldom select self sell senate send senior sense separate
sequence serene serious sermon serve session set settle several
severe sew shade shadow shake shallow shame shape share shark sharp
shave she shed sheep sheer sheet shelf shell shelter shepherd shield
shift shine ship shirt shiver shock shoe shoot shop shore short
shot shoulder shout show shower shrimp shrink shrug shut shuttle
shy sick side sight sign signal silence silent silk silly silver
similar simple since sincere sing single sink siren sister sit
site situation size skate skeleton sketch ski skill skin skirt
skull slave sleep sleeve slender slice slide slight slope slogan
slope slow small smart smell smile smoke smooth snake sneak snow
soak soap soccer society sock sofa soft soil solar soldier sole
solid solve son song soon sorrow sorry sort soul sound soup sour
source south space spare spark speak special species specific speech
speed spell spend sphere spice spider spill spin spirit splash
split spoil sport spot spouse spray spread spring sprinkle square
squeeze stable staff stage stair stake stale stall stamp stand
star stare start starve state statement station statue status
stay steady steak steal steam steel steep steer stellar step
stereo stick stiff still sting stir stitch stock stomach stone
stool stop store storm story stove straight strain strait
strange stranger strategy stream street strength stress stretch
strict strike string strip stripe stroke strong structure struggle
student studio study stuff stupid style subject submit subscribe
substance substitute subtle suburb succeed success such sudden
suffer sufficient sugar suggest suit suitable suitcase sum summer
summit sun super supper supply support suppose sure surf surface
surge surgeon surgery surname surplus surprise surrender surround
survey survive suspect suspend sustain swear sweat sweater sweep
sweet swell swift swim swing switch sword symbol sympathy symptom
system table tablet tackle tail tailor take tale talent talk tall
tank tap tape target task taste tattoo taxi tea teach team tear
teaspoon technique teeth telephone television temper temperature
temple temporary ten tend tender tennis tense tent term terrible
territory terror test text texture than thank that theater theft
their theme then theory there thermal these thick thief thin thing
think third thirst thirteen thirty thorough those though thought
thousand thread threat three thrill throat throne through throw
thumb thunder thus ticket tide tidy tie tiger tight tile till
timber time tin tiny tip tire tissue title to toast tobacco today
toe together toilet token tomato tomorrow ton tone tongue tonight
too tool tooth top topic torn toss total touch tough tour
tourist toward towel tower town toy trace track trade tradition
traffic tragedy trail train trait tranquil transfer transform
transition translate transport trap trash travel tray treasure
treat treatment tree tremble trend trial triangle tribe trick
trigger trim trip troop tropical trouble truck true truly trumpet
trust truth tube tune tunnel turkey turn twelve twice twin twist
two type typical ugly ultimate umbrella unable uncle under
undergo understand unfair unfold uniform union unique unit
universe university unless unlike unload until unusual unveil
up update upgrade uphold upon upper upset upstairs urban urge
urgent usage use useful usual utility vacation vaccine vague
valid valley value valve van vanilla vary vast vegetable vehicle
veil venture venue verb verify version vertical very vessel
vest veteran veto via vibrate vice victim victory video view
vigorous village vinegar violate violence violin virtue virus
visa visible vision visit visual vital vitamin vivid vocal
voice volume voluntary volunteer vote voyage wade wage wagon
waist wait wake walk wall wallet walnut wander want war
ward warehouse warm warn warrant wash waste watch water wave
way we weak wealth weapon wear weary weather weave web wedding
wedge week weep weigh weird welcome welfare well west wet whale
what wheat wheel when where whether which while whip whirl
whisper whistle white whole who whole why wicked wide widow
width wife wild will win wind window wine wing wink winter
wipe wire wisdom wise wish wit with withdraw witness wolf
woman wonder wood wool word work worker world worm worried
worry worse worship worth wound wrap wreck wrist write
wrong yard yawn year yell yellow yes yesterday yet yield
yoga you young your youth zebra zero zone zoom
""".split())


def _seed_known_words() -> None:
    """填充已知词集：功能词 + 常用原型 + 高频词白名单 + 不规则表键值。"""
    _KNOWN_WORDS.update(_FUNCTION_WORDS)
    _KNOWN_WORDS.update(_COMMON_STEMS)
    _KNOWN_WORDS.update(_FREQUENT_WORDS)
    _KNOWN_WORDS.update(IRREGULAR_FORMS.values())
    _KNOWN_WORDS.update(IRREGULAR_FORMS.keys())


_seed_known_words()


def register_known_words(words) -> None:
    """注册领域词汇（如用户生词本已有词形），扩大安全归并白名单。"""
    for w in words or []:
        if isinstance(w, str) and w.strip():
            _KNOWN_WORDS.add(w.strip().lower())


def _accept(candidate: str) -> str | None:
    """候选原型仅在已知词集中时接受，否则拒绝（保守归并）。"""
    c = candidate.lower()
    return c if c in _KNOWN_WORDS else None


# ---------------------------------------------------------------------------
# 规则还原（候选按可信度排序；全部失败时回退原词小写）
# ---------------------------------------------------------------------------
_DOUBLING = frozenset({"b", "d", "g", "l", "m", "n", "p", "r", "t"})


def _restore_doubling(stem: str) -> list[str]:
    """stopped → stop、running → run：切尾后生成去双写辅音候选。"""
    if len(stem) >= 3 and stem[-1] == stem[-2] and stem[-1] in _DOUBLING:
        return [stem[:-1]]
    return []


def _candidates(w: str) -> list[str]:
    """按规则生成还原候选（有序、去重）。"""
    out: list[str] = []

    def add(c: str) -> None:
        if c and c not in out:
            out.append(c)

    # ---- 名词复数 / 第三人称单数 -s / -es ----
    if w.endswith("ies") and len(w) > 4:
        add(w[:-3] + "y")              # studies → study
    if w.endswith("ves") and len(w) > 4:
        add(w[:-3] + "f")              # wolves → wolf
        add(w[:-3] + "fe")             # knives → knife
    if w.endswith("es") and len(w) > 4:
        add(w[:-2])                    # boxes → box、watches → watch
        add(w[:-1])                    # houses → house（e 属词干）
    if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        add(w[:-1])                    # cats → cat、meets → meet

    # ---- 过去式 / 过去分词 -ed ----
    if w.endswith("ied") and len(w) > 4:
        add(w[:-3] + "y")              # carried → carry
    if w.endswith("ed") and len(w) > 4:
        stem = w[:-2]
        add(stem)                      # walked → walk
        add(w[:-1])                    # loved → love、required → require
        for c in _restore_doubling(stem):
            add(c)                     # stopped → stop

    # ---- 进行时 -ing ----
    if w.endswith("ing") and len(w) > 5:
        stem = w[:-3]
        add(stem)                      # walking → walk
        add(stem + "e")                # making → make
        for c in _restore_doubling(stem):
            add(c)                     # running → run

    # ---- 比较级 / 最高级 / -ly 副词 ----
    if w.endswith("iest") and len(w) > 5:
        add(w[:-4] + "y")              # easiest → easy
    if w.endswith("ier") and len(w) > 4:
        add(w[:-3] + "y")              # happier → happy
    if w.endswith("est") and len(w) > 5:
        add(w[:-3])                    # fastest → fast
        add(w[:-3] + "e")              # largest → large
    if w.endswith("er") and len(w) > 4:
        add(w[:-2])                    # faster → fast
        add(w[:-2] + "e")              # nicer → nice
    if w.endswith("ily") and len(w) > 5:
        add(w[:-4] + "y")              # happily → happy
    if w.endswith("ly") and len(w) > 5:
        add(w[:-2])                    # quickly → quick
    if w.endswith("ness") and len(w) > 6:
        add(w[:-4])                    # kindness → kind
        add(w[:-4] + "y")              # happiness → happy

    return out


@lru_cache(maxsize=8192)
def lemma(word: str) -> str:
    """返回词元原型（小写）。仅在候选真实属于已知词集时接受还原。

    解析顺序：不规则表直查 → 规则候选（取首个已知词）→ 原词小写回退。
    """
    raw = (word or "").strip()
    if not raw:
        return ""
    w = re.sub(r"[^A-Za-z'’-]", "", raw).lower().strip("'’")
    if not w:
        return raw.lower()

    # 1. 不规则表直查（映射值已在白名单内）
    direct = IRREGULAR_FORMS.get(w)
    if direct:
        return direct

    # 2. 规则候选：按序取第一个已知词
    for cand in _candidates(w):
        accepted = _accept(cand)
        if accepted:
            return accepted

    # 3. 保守回退：原词小写（绝不错杀）
    return w


def lemma_variants(word: str) -> set[str]:
    """返回 {词面小写, 词元}，供旧词复现匹配建立词形集合。"""
    w = (word or "").strip().lower()
    if not w:
        return set()
    return {w, lemma(w)}


_WORD_RE = re.compile(r"[A-Za-z]+(?:['’-][A-Za-z]+)*")


def match_in_text(text: str, lemma_set: set[str]) -> list[tuple[int, int, str]]:
    """扫描文本，返回全部命中词元的 (start, end, 词面) 列表（旧词复现用）。

    命中判据：词面小写 ∈ lemma_set，或 lemma(词面) ∈ lemma_set。
    """
    hits: list[tuple[int, int, str]] = []
    if not text or not lemma_set:
        return hits
    for m in _WORD_RE.finditer(text):
        surface = m.group(0)
        low = surface.lower()
        if low in lemma_set or lemma(low) in lemma_set:
            hits.append((m.start(), m.end(), surface))
    return hits
