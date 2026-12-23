// dir_load: nwn-director's script (see README.md).
//
// director.py makes a copy of a module with this script in two places: as its OnModuleLoad (which
// still runs the module's own load script, module variable DIRECTOR_ONLOAD), and as the spawn
// script of an invisible anchor creature in the first area to film. Whichever runs first starts
// the director. The anchor is there for modules whose framework takes over the module's events
// before they load (the Core Framework does): it spawns while the module loads, and nothing has
// hooked it.
//
// Once started, the director waits for the cameraman (the game client that renders the shots and
// gets recorded), then films every shot in DIRECTOR_SHOTS in turn. The camera follows an
// invisible walker (appearance.2da row 298, Invisible_Human_Male, base game):
//   walk  the walker walks the area's route and the camera follows it from behind at eye level
//   spot  the walker stands at a place (a point, or an object by tag) and the camera circles it;
//         with an "event", that runs DIRECTOR_EVENT_DELAY seconds in, so the clip shows before
//         and after (stills: it runs first, and the stills wait DIRECTOR_EVENT_DELAY); with a
//         "facing", the circle starts looking that way (as a player standing
//         there faced, from a bug report)
//   scene the cameraman, visible and out of cutscene mode, stands at a place (as a spot) and its
//         "event" runs on it at the roll: the module's own scripts (a cutscene) move the player and
//         the camera, and nwn-director only records, for the shot's seconds
//   actor a creature (director.py's "template", dir_act<n>) stands, walks and runs its "steps" in a
//         loop from "at"; the camera circles it, follows it from the side, or watches the middle of
//         its path ("camera": circle, side, fixed)
//
// Module variables (set by director.py):
//   DIRECTOR_ONLOAD  string  the module's own OnModuleLoad script
//   DIRECTOR_SHOTS   string  JSON list of shots, each {"name", "area", "kind": "walk" | "spot",
//                            "encounters": [[x, y], ...], and for a walk "stops": [[x, y], ...],
//                            for a spot "at": [x, y] or "tag": "TAG", maybe "facing": degrees
//                            (0 east, 90 north) and maybe "event": the script to run (the
//                            module's, or dir_ev<n>: the event's code, compiled by director.py),
//                            maybe "look": a look from looks.json as director.py resolves it
//                            (its area is then director.py's copy with the look's light)}
//   DIRECTOR_SECONDS float   seconds to film each shot at most
//   DIRECTOR_RUN     int     TRUE: the walker runs
//   DIRECTOR_STILLS  int     stills instead of video: spots turn through this many angles, each
//                            held until director.py has saved its still (it counts them in the
//                            campaign database "director", table stills); a flight with "poses"
//                            (director.py: where the carrier and camera are at each still) stops at each
//   DIRECTOR_NO_FOG  int     TRUE: no fog in any shot, a look's included
//   DIRECTOR_OBJECTS int     stills: the placeables, creatures and doors within this many metres of the shot are
//                            logged before each still (OBJECT lines), for director.py's --objects
//
// A spot's "camera" ({"dist", "pitch", "pivot"}, director.py's --eye and --distance) replaces
// DIRECTOR_SPOT_DIST, _PITCH and DIRECTOR_PIVOT_HEIGHT.
//
// A point is [x, y], or [x, y, x2, y2] with a second choice (the two sides of a door).
//
// Lines in the server log tell director.py what to do:
//   "DIRECTOR: ROLL <name>"  start recording <name>.mp4 (stills: start shot <name>)
//   "DIRECTOR: STILL <n> {}" stills: the camera is at angle n; save it, then count it. The JSON is the still as the
//                            server has it, for director.py's camera log: the area, the walker the camera follows,
//                            and the camera asked for
//   "DIRECTOR: OBJECT <n> {}" --objects: an object near the still at angle n (before its STILL line)
//   "DIRECTOR: CUT"          stop recording
//   "DIRECTOR: END"          all shots done
//   "DIRECTOR: event ..."    an event ran
//   "DIRECTOR: look ..."     a look was set

const int DIRECTOR_WALKER_APPEARANCE = 298; // appearance.2da Invisible_Human_Male
const float DIRECTOR_TICK = 1.0;            // seconds between camera updates
const int DIRECTOR_CAM_FPS = 30;            // a circling camera is set this often a second: one big turn a tick stuttered
const float DIRECTOR_LOAD_TIME = 6.0;       // seconds for the client to load an area
// Camera: pitch 1 looks straight down, 89 is level.
const float DIRECTOR_WALK_DIST = 7.0;
const float DIRECTOR_WALK_PITCH = 78.0;
const float DIRECTOR_SPOT_DIST = 9.0;
const float DIRECTOR_SPOT_PITCH = 68.0;
const float DIRECTOR_EVENT_DELAY = 3.0;     // seconds into a spot before its event runs
const float DIRECTOR_PIVOT_HEIGHT = 1.0;    // metres above the walker or pivot the camera turns round (not flights)
const int DIRECTOR_OBJECTS_MAX = 300;       // --objects: at most this many logged a still

void Dir_Log(string sMsg)
{
    WriteTimestampedLogEntry("DIRECTOR: " + sMsg);
}

object Dir_Area(string sResRef)
{
    object oArea = GetFirstArea();
    while (GetIsObjectValid(oArea))
    {
        if (GetResRef(oArea) == sResRef)
            return oArea;
        oArea = GetNextArea();
    }
    return OBJECT_INVALID;
}

// Shot n (from 0), or JSON null past the end. The list is parsed once (Dir_Shot runs every tick).
json Dir_Shot(int n)
{
    object oModule = GetModule();
    json jShots = GetLocalJson(oModule, "DIRECTOR_SHOTS");
    if (JsonGetType(jShots) != JSON_TYPE_ARRAY)
    {
        jShots = JsonParse(GetLocalString(oModule, "DIRECTOR_SHOTS"));
        SetLocalJson(oModule, "DIRECTOR_SHOTS", jShots);
    }
    return JsonArrayGet(jShots, n);
}

string Dir_ShotString(json jShot, string sKey)
{
    return JsonGetString(JsonObjectGet(jShot, sKey));
}

float Dir_JsonFloat(json j, string sKey, float fDefault)
{
    json v = JsonObjectGet(j, sKey);
    int t = JsonGetType(v);
    return (t == JSON_TYPE_FLOAT || t == JSON_TYPE_INTEGER) ? JsonGetFloat(v) : fDefault;
}

int Dir_JsonInt(json j, string sKey, int nDefault)
{
    json v = JsonObjectGet(j, sKey);
    return JsonGetType(v) == JSON_TYPE_INTEGER ? JsonGetInt(v) : nDefault;
}

// (fX, fY) on the ground, if it is somewhere a creature can walk.
int Dir_Walkable(object oArea, float fX, float fY)
{
    int nMaterial = GetSurfaceMaterial(Location(oArea, Vector(fX, fY, 0.0), 0.0));
    return nMaterial > 0 && Get2DAString("surfacemat", "Walk", nMaterial) == "1";
}

// (fX, fY) on the ground, or the nearest walkable spot within 5 m if it is off the walkmesh (a
// door's frame, inside a building).
location Dir_Ground(object oArea, float fX, float fY)
{
    if (!Dir_Walkable(oArea, fX, fY))
    {
        float fR, fA;
        int bFound = FALSE;
        for (fR = 1.0; fR <= 5.0 && !bFound; fR += 1.0)
            for (fA = 0.0; fA < 360.0 && !bFound; fA += 30.0)
                if (Dir_Walkable(oArea, fX + fR * cos(fA), fY + fR * sin(fA)))
                {
                    fX += fR * cos(fA);
                    fY += fR * sin(fA);
                    bFound = TRUE;
                }
    }
    location l = Location(oArea, Vector(fX, fY, 0.0), 0.0);
    return Location(oArea, Vector(fX, fY, GetGroundHeight(l)), 0.0);
}

// A point ([x, y] or [x, y, x2, y2]) on the ground.
location Dir_Point(object oArea, json jPoint)
{
    float fX = JsonGetFloat(JsonArrayGet(jPoint, 0));
    float fY = JsonGetFloat(JsonArrayGet(jPoint, 1));
    if (JsonGetLength(jPoint) >= 4 && !Dir_Walkable(oArea, fX, fY))
    {
        fX = JsonGetFloat(JsonArrayGet(jPoint, 2));
        fY = JsonGetFloat(JsonArrayGet(jPoint, 3));
    }
    return Dir_Ground(oArea, fX, fY);
}

// The object tagged sTag in oArea, or OBJECT_INVALID.
object Dir_Tagged(object oArea, string sTag)
{
    int n = 0;
    object o = GetObjectByTag(sTag, n);
    while (GetIsObjectValid(o))
    {
        if (GetArea(o) == oArea)
            return o;
        o = GetObjectByTag(sTag, ++n);
    }
    return OBJECT_INVALID;
}

// Where a shot starts: a walk's first stop, a spot's point or tagged object.
location Dir_Start(object oArea, json jShot)
{
    if (Dir_ShotString(jShot, "kind") == "walk")
        return Dir_Point(oArea, JsonArrayGet(JsonObjectGet(jShot, "stops"), 0));
    string sTag = Dir_ShotString(jShot, "tag");
    if (sTag != "")
    {
        object o = Dir_Tagged(oArea, sTag);
        if (!GetIsObjectValid(o))
            return Location(OBJECT_INVALID, Vector(), 0.0);
        vector v = GetPosition(o);
        return Dir_Ground(oArea, v.x, v.y);
    }
    return Dir_Point(oArea, JsonObjectGet(jShot, "at"));
}

// Camera moves run on the cameraman: SetCameraFacing acts on the calling player's camera. The direction is kept
// for a look's lightning, which strikes behind the camera.
void Dir_Cam(object oCam, float fDir, float fDist, float fPitch, int nTransition)
{
    SetLocalFloat(GetModule(), "DIRECTOR_CAM_DIR", fDir);
    AssignCommand(oCam, SetCameraFacing(fDir, fDist, fPitch, nTransition));
}

// A spot's camera: its shot's "camera" (--eye, --distance), else the default.
float Dir_SpotDist(json jShot)
{
    return Dir_JsonFloat(JsonObjectGet(jShot, "camera"), "dist", DIRECTOR_SPOT_DIST);
}

float Dir_SpotPitch(json jShot)
{
    return Dir_JsonFloat(JsonObjectGet(jShot, "camera"), "pitch", DIRECTOR_SPOT_PITCH);
}

float Dir_SpotPivot(json jShot)
{
    return Dir_JsonFloat(JsonObjectGet(jShot, "camera"), "pivot", DIRECTOR_PIVOT_HEIGHT);
}

// A GFF field of jGff (TemplateToJson / ObjectToJson form) set to a new value of the same type.
json Dir_GffSet(json jGff, string sField, json jValue)
{
    json jField = JsonObjectGet(jGff, sField);
    if (JsonGetType(jField) != JSON_TYPE_OBJECT)
        return jGff;
    return JsonObjectSet(jGff, sField, JsonObjectSet(jField, "value", jValue));
}

// ---------------------------------------------------------------- looks

// jLook's sKey as an int, or nDefault if it has none.
int Dir_LookInt(json jLook, string sKey, int nDefault)
{
    json j = JsonObjectGet(jLook, sKey);
    return JsonGetType(j) == JSON_TYPE_INTEGER ? JsonGetInt(j) : nDefault;
}

float Dir_LookFloat(json jLook, string sKey)
{
    return JsonGetFloat(JsonObjectGet(jLook, sKey));
}

// A temporary placeable for a look (mist, fog, a light), made as Dir_Walker makes the walker: the stock invisible
// object, with a placeables.2da appearance (-1: stays invisible). Tagged DIR_TMP, destroyed after the cut.
object Dir_Temp(location lLoc, int nAppearance)
{
    json j = TemplateToJson("plc_invisobj", RESTYPE_UTP);
    if (nAppearance >= 0)
        j = Dir_GffSet(j, "Appearance", JsonInt(nAppearance));
    j = Dir_GffSet(j, "Tag", JsonString("DIR_TMP"));
    j = Dir_GffSet(j, "Plot", JsonInt(1));
    object o = JsonToObject(j, lLoc);
    SetName(o, " ");
    SetObjectUiDiscoveryMask(o, OBJECT_UI_DISCOVERY_NONE);
    SetObjectVisibleDistance(o, 100.0);
    return o;
}

// (fX, fY) is in a hollow: the ground there is lower than all around it, 5, 10 and 15 m out.
int Dir_Hollow(object oArea, float fX, float fY, float fZ)
{
    float fR, fA;
    for (fR = 5.0; fR <= 15.0; fR += 5.0)
        for (fA = 0.0; fA < 360.0; fA += 45.0)
        {
            location l = Location(oArea, Vector(fX + fR * cos(fA), fY + fR * sin(fA), 0.0), 0.0);
            if (GetSurfaceMaterial(l) <= 0 || GetGroundHeight(l) < fZ + 0.3)
                return FALSE;
        }
    return TRUE;
}

// A look's mist near lAt: a "water" placeable over water (surfacemat.2da IsWater) and a "hollow" one in hollows, at
// most "max", none within 8 m of another. If the place has neither, one "hollow" at lAt, so a misty look is misty.
void Dir_Mist(object oArea, json jMist, location lAt)
{
    int nWater = Dir_LookInt(jMist, "water", -1);
    int nHollow = Dir_LookInt(jMist, "hollow", -1);
    int nMax = Dir_LookInt(jMist, "max", 12);
    float fRange = Dir_LookFloat(jMist, "range");
    float fWidth = 10.0 * GetAreaSize(AREA_WIDTH, oArea) - 2.5;
    float fHeight = 10.0 * GetAreaSize(AREA_HEIGHT, oArea) - 2.5;
    vector vAt = GetPositionFromLocation(lAt);
    float fX0 = vAt.x - fRange < 2.5 ? 2.5 : vAt.x - fRange;
    float fY0 = vAt.y - fRange < 2.5 ? 2.5 : vAt.y - fRange;
    json jTaken = JsonArray();
    int nPlaced = 0;
    float fX, fY;
    for (fY = fY0; fY <= fHeight && fY <= vAt.y + fRange && nPlaced < nMax; fY += 5.0)
        for (fX = fX0; fX <= fWidth && fX <= vAt.x + fRange && nPlaced < nMax; fX += 5.0)
        {
            location l = Location(oArea, Vector(fX, fY, 0.0), 0.0);
            int nMaterial = GetSurfaceMaterial(l);
            if (nMaterial <= 0)
                continue;
            float fZ = GetGroundHeight(l);
            int nRow = -1;
            if (Get2DAString("surfacemat", "IsWater", nMaterial) == "1")
                nRow = nWater;
            else if (nHollow >= 0 && Dir_Hollow(oArea, fX, fY, fZ))
                nRow = nHollow;
            if (nRow < 0)
                continue;
            int i, bNear = FALSE;
            for (i = 0; i < JsonGetLength(jTaken) && !bNear; i += 2)
                bNear = fabs(JsonGetFloat(JsonArrayGet(jTaken, i)) - fX) < 8.0
                    && fabs(JsonGetFloat(JsonArrayGet(jTaken, i + 1)) - fY) < 8.0;
            if (bNear)
                continue;
            Dir_Temp(Location(oArea, Vector(fX, fY, fZ), 0.0), nRow);
            jTaken = JsonArrayInsert(JsonArrayInsert(jTaken, JsonFloat(fX)), JsonFloat(fY));
            nPlaced++;
        }
    if (nPlaced == 0 && nHollow >= 0)
    {
        Dir_Temp(lAt, nHollow);
        nPlaced = 1;
    }
    Dir_Log("look mist: " + IntToString(nPlaced) + " placeables");
}

// Every tile's two main lights in one lightcolor.2da colour.
void Dir_TileLights(object oArea, int nColor)
{
    int nWidth = GetAreaSize(AREA_WIDTH, oArea);
    int nHeight = GetAreaSize(AREA_HEIGHT, oArea);
    int x, y;
    for (y = 0; y < nHeight; y++)
        for (x = 0; x < nWidth; x++)
            SetTileMainLightColor(Location(oArea, Vector(10.0 * x + 5.0, 10.0 * y + 5.0, 0.0), 0.0), nColor, nColor);
    RecomputeStaticLighting(oArea);
}

// A shot's look before the camera rolls (the time and weather are Dir_Set's): sky, fog, tile lights, wind, mist and
// the moon. The sun's and moon's own colours can't be set by script: the area is director.py's copy with them.
void Dir_Look(object oArea, json jLook, location lAt, int bWalk)
{
    int nSky = Dir_LookInt(jLook, "sky", -1);
    if (nSky >= 0)
        SetSkyBox(nSky, oArea);
    json jFog = JsonObjectGet(jLook, "fog");
    if (JsonGetType(jFog) == JSON_TYPE_OBJECT)
    {
        // The amount has no fade: it is set now, and only the colour fades.
        SetFogColor(FOG_TYPE_ALL, Dir_LookInt(jFog, "color", 0), oArea, Dir_LookFloat(jFog, "fade"));
        int nAmount = Dir_LookInt(jFog, "amount", -1);
        if (nAmount >= 0)
            SetFogAmount(FOG_TYPE_ALL, nAmount, oArea);
    }
    int nTileLight = Dir_LookInt(jLook, "tileLight", -1);
    if (nTileLight >= 0)
        Dir_TileLights(oArea, nTileLight);
    json jWind = JsonObjectGet(jLook, "wind");
    if (JsonGetType(jWind) == JSON_TYPE_OBJECT)
        SetAreaWind(oArea, Vector(Dir_LookFloat(jWind, "x"), Dir_LookFloat(jWind, "y"), Dir_LookFloat(jWind, "z")),
            Dir_LookFloat(jWind, "magnitude"), Dir_LookFloat(jWind, "yaw"), Dir_LookFloat(jWind, "pitch"));
    json jMist = JsonObjectGet(jLook, "mist");
    if (JsonGetType(jMist) == JSON_TYPE_OBJECT)
        Dir_Mist(oArea, jMist, lAt);
    // The moon: a light high over a spot (a walk's is on the walker, Dir_LookWalker).
    json jMoon = JsonObjectGet(jLook, "moon");
    if (JsonGetType(jMoon) == JSON_TYPE_OBJECT && !bWalk)
    {
        vector v = GetPositionFromLocation(lAt);
        object oMoon = Dir_Temp(Location(oArea, Vector(v.x, v.y, v.z + Dir_LookFloat(jMoon, "height")), 0.0), -1);
        ApplyEffectToObject(DURATION_TYPE_PERMANENT, EffectVisualEffect(Dir_LookInt(jMoon, "light", 0)), oMoon);
    }
    Dir_Log("look " + JsonGetString(JsonObjectGet(jLook, "id")) + " set");
}

// A walk's moon goes with the walker.
void Dir_LookWalker(object oWalker, json jLook)
{
    json jMoon = JsonObjectGet(jLook, "moon");
    if (JsonGetType(jMoon) == JSON_TYPE_OBJECT)
        ApplyEffectToObject(DURATION_TYPE_PERMANENT, EffectVisualEffect(Dir_LookInt(jMoon, "light", 0)), oWalker);
}

// A look's lightning while shot nShot rolls: a strike behind the camera, out of shot (its flash and thunder are
// what's seen and heard), every few seconds.
void Dir_Lightning(object oWalker, int nShot, json jLightning)
{
    if (GetLocalInt(GetModule(), "DIRECTOR_ROLLING") != nShot + 1 || !GetIsObjectValid(oWalker))
        return;
    float fDir = GetLocalFloat(GetModule(), "DIRECTOR_CAM_DIR") + 180.0 + IntToFloat(Random(121) - 60);
    float fDistMin = Dir_LookFloat(jLightning, "distMin");
    float fDist = fDistMin + (Dir_LookFloat(jLightning, "distMax") - fDistMin) * IntToFloat(Random(101)) / 100.0;
    vector v = GetPosition(oWalker);
    location l = Location(GetArea(oWalker), Vector(v.x + fDist * cos(fDir), v.y + fDist * sin(fDir), v.z), 0.0);
    ApplyEffectAtLocation(DURATION_TYPE_INSTANT, EffectVisualEffect(Dir_LookInt(jLightning, "effect", 0)), l);
    float fEveryMin = Dir_LookFloat(jLightning, "everyMin");
    float fNext = fEveryMin + (Dir_LookFloat(jLightning, "everyMax") - fEveryMin) * IntToFloat(Random(101)) / 100.0;
    DelayCommand(fNext, Dir_Lightning(oWalker, nShot, jLightning));
}

// As the camera rolls: a look's fog colour fades over the take, and its lightning starts.
void Dir_LookRoll(object oWalker, int nShot, json jLook)
{
    SetLocalInt(GetModule(), "DIRECTOR_ROLLING", nShot + 1);
    if (JsonGetType(jLook) != JSON_TYPE_OBJECT)
        return;
    int nTakeFog = Dir_LookInt(jLook, "takeFog", -1);
    if (nTakeFog >= 0)
        SetFogColor(FOG_TYPE_ALL, nTakeFog, GetArea(oWalker), GetLocalFloat(GetModule(), "DIRECTOR_SECONDS"));
    json jLightning = JsonObjectGet(jLook, "lightning");
    if (JsonGetType(jLightning) == JSON_TYPE_OBJECT)
        DelayCommand(1.0, Dir_Lightning(oWalker, nShot, jLightning));
}

// After the cut: the look's temporary placeables go, its lightning stops, and the area's weather is its own again.
// The rest (sky, fog, tile lights, wind) stays in the copy, which only shots in the same look use, and they set it.
void Dir_Unlook(object oArea)
{
    DeleteLocalInt(GetModule(), "DIRECTOR_ROLLING");
    int n = 0;
    object o = GetObjectByTag("DIR_TMP", n);
    while (GetIsObjectValid(o))
    {
        if (GetArea(o) == oArea)
            DestroyObject(o);
        o = GetObjectByTag("DIR_TMP", ++n);
    }
    SetWeather(oArea, WEATHER_USE_AREA_SETTINGS);
}

// Set the clock to nHour:00. SetTime only goes forward: an hour not ahead of now is the next day's, and a jump of a
// whole day (dusk to the next dusk) left the client showing the night sky over dusk light (the second golden-hour
// shot of a run). So such a jump goes a phase at a time (night, dawn, day, then on), each step forward and short.
void Dir_SetClock(int nHour)
{
    int nNow = GetTimeHour();
    if (nHour > nNow)
    {
        SetTime(nHour, 0, 0, 0);
        return;
    }
    json jH = JsonParse(GetLocalString(GetModule(), "DIRECTOR_HOURS"));
    int nDawn = Dir_JsonInt(jH, "dawn", 6);
    int nDusk = Dir_JsonInt(jH, "dusk", 18);
    int i;
    for (i = 1; i <= 24; i++)
    {
        int h = (nNow + i) % 24;
        if (h == nHour)
        {
            SetTime(h, 0, 0, 0);
            return;
        }
        if (h == nDawn || h == (nDawn + 1) % 24 || h == nDusk || h == (nDusk + 1) % 24)
            SetTime(h, 0, 0, 0);
    }
}

// The shot's time (10:00, or its look's) and weather (clear, or its look's), every encounter on, then its look.
// SetTime comes first, before anything of the shot is scheduled: it runs every pending DelayCommand at once.
void Dir_Set(object oArea, json jShot, location lAt)
{
    json jLook = JsonObjectGet(jShot, "look");
    Dir_SetClock(Dir_LookInt(jLook, "hour", Dir_JsonInt(jShot, "hour", 10)));
    SetWeather(oArea, Dir_LookInt(jLook, "weather", WEATHER_CLEAR));
    object o = GetFirstObjectInArea(oArea);
    while (GetIsObjectValid(o))
    {
        if (GetObjectType(o) == OBJECT_TYPE_ENCOUNTER)
            SetEncounterActive(TRUE, o);
        o = GetNextObjectInArea(oArea);
    }
    if (JsonGetType(jLook) == JSON_TYPE_OBJECT)
        Dir_Look(oArea, jLook, lAt, Dir_ShotString(jShot, "kind") == "walk" || Dir_ShotString(jShot, "kind") == "flight");
    if (GetLocalInt(GetModule(), "DIRECTOR_NO_FOG"))
        SetFogAmount(FOG_TYPE_ALL, 0, oArea);
}

// The invisible walker the camera follows. Made from the stock commoner blueprint with every
// script blanked before it exists, so none of the module's scripts (a custom spawn script, waypoint
// walking, AI) ever run on it. It can't be hurt and monsters leave it alone.
object Dir_Walker(location lLoc, int nWalkRate = -1)
{
    json j = TemplateToJson("nw_commale", RESTYPE_UTC);
    string sScripts = "ScriptAttacked,ScriptDamaged,ScriptDeath,ScriptDialogue,ScriptDisturbed,ScriptEndRound,"
        + "ScriptHeartbeat,ScriptOnBlocked,ScriptOnNotice,ScriptRested,ScriptSpawn,ScriptSpellAt,ScriptUserDefine,";
    int nStart = 0;
    int nComma = FindSubString(sScripts, ",");
    while (nComma >= 0)
    {
        j = Dir_GffSet(j, GetSubString(sScripts, nStart, nComma - nStart), JsonString(""));
        nStart = nComma + 1;
        nComma = FindSubString(sScripts, ",", nStart);
    }
    j = Dir_GffSet(j, "Appearance_Type", JsonInt(DIRECTOR_WALKER_APPEARANCE));
    j = Dir_GffSet(j, "Tag", JsonString("DIRECTOR_WALKER"));
    j = Dir_GffSet(j, "Conversation", JsonString(""));
    if (nWalkRate >= 0)
        j = Dir_GffSet(j, "WalkRate", JsonInt(nWalkRate));
    object oWalker = JsonToObject(j, lLoc);

    SetName(oWalker, " ");
    SetPlotFlag(oWalker, TRUE);
    SetObjectUiDiscoveryMask(oWalker, OBJECT_UI_DISCOVERY_NONE);
    SetObjectVisibleDistance(oWalker, 100.0);
    // Cutscene invisibility too: in an area that cycles day and night, the invisible model still casts a shadow.
    effect e = SupernaturalEffect(EffectLinkEffects(EffectSanctuary(255), EffectLinkEffects(EffectCutsceneGhost(),
        EffectVisualEffect(VFX_DUR_CUTSCENE_INVISIBILITY))));
    ApplyEffectToObject(DURATION_TYPE_PERMANENT, e, oWalker);
    return oWalker;
}

// The cameraman stays out of shot (invisible, no collision), unnoticed (ethereal: Greater
// Sanctuary, so nothing attacks it), and in cutscene mode (no interface).
void Dir_Hide(object oCam)
{
    effect eHide = SupernaturalEffect(EffectLinkEffects(EffectEthereal(), EffectLinkEffects(
        EffectVisualEffect(VFX_DUR_CUTSCENE_INVISIBILITY), EffectCutsceneGhost())));
    ApplyEffectToObject(DURATION_TYPE_PERMANENT, eHide, oCam);
    SetCutsceneMode(oCam, TRUE);
}

// A scene films the player as players see them: the cameraman's hiding comes off, the camera is theirs.
void Dir_Unhide(object oCam)
{
    effect e = GetFirstEffect(oCam);
    while (GetIsEffectValid(e))
    {
        if (GetEffectSubType(e) == SUBTYPE_SUPERNATURAL && GetEffectDurationType(e) == DURATION_TYPE_PERMANENT)
            RemoveEffect(oCam, e);
        e = GetNextEffect(oCam);
    }
    SetCutsceneMode(oCam, FALSE);
    SetCameraFlags(oCam, 0);
    SetCameraLimits(oCam);
}

// Keep the cameraman near the walker (AttachCamera needs it perceived). A move to a location, not
// to the walker: moving to or following an object makes it the action target, and the client rings it.
void Dir_Keep(object oCam, object oWalker)
{
    // A flight's carrier can be faster than the cameraman runs: far behind, it is jumped along (out of shot).
    if (GetDistanceBetween(oCam, oWalker) > 12.0 && GetLocalInt(oWalker, "DIRECTOR_FLIGHT"))
    {
        AssignCommand(oCam, ClearAllActions());
        AssignCommand(oCam, JumpToLocation(GetLocation(oWalker)));
    }
    else if (GetDistanceBetween(oCam, oWalker) > 4.0)
    {
        AssignCommand(oCam, ClearAllActions());
        AssignCommand(oCam, ActionMoveToLocation(GetLocation(oWalker), TRUE));
    }
}

void Dir_DoShot(object oCam, int nShot);
float Dir_SpotDir(json jShot, float fElapsed, float fSeconds);

// An actor shot's creature, made from its resource (director.py's dir_act<n>) as an area's creature is loaded, so the
// items it wears whole are worn. Plot and unnamed, so nothing in the area minds it and the client shows no name.
object Dir_Actor(location lLoc, json jShot)
{
    object o = JsonToObject(TemplateToJson(Dir_ShotString(jShot, "template"), RESTYPE_UTC), lLoc);
    SetName(o, " ");
    SetPlotFlag(o, TRUE);
    SetObjectUiDiscoveryMask(o, OBJECT_UI_DISCOVERY_NONE);
    SetObjectVisibleDistance(o, 100.0);
    AssignCommand(o, SetFacing(Dir_JsonFloat(jShot, "facing", 0.0)));
    if (!GetIsObjectValid(o))
        Dir_Log("actor: " + Dir_ShotString(jShot, "template") + " did not load");
    return o;
}

// Mounts or dismounts an actor: its phenotype and tail (a horse is a tail under a mounted phenotype).
void Dir_ActorLooks(object oActor, int nPhenotype, int nTail, string sMove)
{
    SetPhenoType(nPhenotype, oActor);
    SetCreatureTailType(nTail, oActor);
    Dir_Log("actor " + sMove + ": phenotype " + IntToString(nPhenotype) + ", tail " + IntToString(nTail));
}

// Queues an actor's steps (["stand", seconds], ["walk" | "run", [x, y]], ["mount" | "dismount", phenotype, tail]),
// then itself again, so they loop until the cut destroys the actor.
void Dir_ActorSteps(object oActor, object oArea, json jSteps)
{
    int n = JsonGetLength(jSteps);
    int i;
    for (i = 0; i < n; i++)
    {
        json j = JsonArrayGet(jSteps, i);
        string sMove = JsonGetString(JsonArrayGet(j, 0));
        if (sMove == "stand")
            AssignCommand(oActor, ActionWait(JsonGetFloat(JsonArrayGet(j, 1))));
        else if (sMove == "walk" || sMove == "run")
            AssignCommand(oActor, ActionForceMoveToLocation(Dir_Point(oArea, JsonArrayGet(j, 1)), sMove == "run", 30.0));
        else
            AssignCommand(oActor, ActionDoCommand(Dir_ActorLooks(oActor, JsonGetInt(JsonArrayGet(j, 1)),
                JsonGetInt(JsonArrayGet(j, 2)), sMove)));
    }
    AssignCommand(oActor, ActionDoCommand(Dir_ActorSteps(oActor, oArea, jSteps)));
}

// An actor shot's camera direction after fElapsed of fSeconds: one circle from its facing, or from the side of its
// path (the camera looks across it, the path running left to right).
float Dir_ActorDir(json jShot, float fElapsed, float fSeconds)
{
    if (Dir_ShotString(jShot, "camera") == "circle")
        return Dir_SpotDir(jShot, fElapsed, fSeconds);
    float fDir = Dir_JsonFloat(jShot, "facing", 0.0) + 90.0;
    return fDir >= 360.0 ? fDir - 360.0 : fDir;
}

// A spot's event (a script: the module's, or the event's code compiled by director.py), run on
// the tagged object, or on the walker standing at the point.
void Dir_Event(object oWalker, object oArea, json jShot)
{
    string sScript = Dir_ShotString(jShot, "event");
    object oSelf = oWalker;
    string sTag = Dir_ShotString(jShot, "tag");
    // A scene's event runs on the cameraman (passed in as oWalker): it is the player the scene is about.
    if (sTag != "" && Dir_ShotString(jShot, "kind") != "scene")
        oSelf = Dir_Tagged(oArea, sTag);
    ExecuteScript(sScript, oSelf);
    Dir_Log("event ran " + sScript);
}

// A movement speed effect of nPercent (more than 0 faster, less slower) on o, in place of the one it had.
void Dir_Pace(object o, int nPercent)
{
    effect e = GetFirstEffect(o);
    while (GetIsEffectValid(e))
    {
        if (GetEffectTag(e) == "DIR_PACE")
            RemoveEffect(o, e);
        e = GetNextEffect(o);
    }
    if (nPercent > 0)
        ApplyEffectToObject(DURATION_TYPE_PERMANENT, TagEffect(SupernaturalEffect(EffectMovementSpeedIncrease(nPercent)), "DIR_PACE"), o);
    else if (nPercent < 0)
        ApplyEffectToObject(DURATION_TYPE_PERMANENT, TagEffect(SupernaturalEffect(EffectMovementSpeedDecrease(-nPercent)), "DIR_PACE"), o);
}

// The pace that takes oCarrier, running, from where it is to vTo in fSecs, as a movement speed effect. Every leg runs,
// so the pace always applies to the move in progress, even on a leg the carrier is late for (at 11 m/s, -99 to +99%
// covers 0.11 to 21.9 m/s). A carrier already past vTo (the leg from vFrom) is early: it is paced to reach the next leg's
// end, vNext, fNext seconds after vTo, so it eases off instead of stopping (none: the slowest pace). Paced by its distance
// back to vTo, it ran on faster the further ahead it got, and a slow 56 s flight ended in 15.
void Dir_PaceFor(object oCarrier, vector vFrom, vector vTo, vector vNext, float fSecs, float fNext, float fRun)
{
    vector vAt = GetPosition(oCarrier);
    float fV;
    if ((vTo.x - vAt.x) * (vTo.x - vFrom.x) + (vTo.y - vAt.y) * (vTo.y - vFrom.y) >= 0.0)
        fV = sqrt((vTo.x - vAt.x) * (vTo.x - vAt.x) + (vTo.y - vAt.y) * (vTo.y - vAt.y)) / fSecs;
    else if (fNext > 0.0)
        fV = sqrt((vNext.x - vAt.x) * (vNext.x - vAt.x) + (vNext.y - vAt.y) * (vNext.y - vAt.y)) / (fSecs + fNext);
    else
        fV = 0.0;
    float fPct = (fV / fRun - 1.0) * 100.0;
    int nPct = FloatToInt(fPct >= 0.0 ? fPct + 0.5 : fPct - 0.5);
    Dir_Pace(oCarrier, nPct > 99 ? 99 : (nPct < -99 ? -99 : nPct));
}

// One frame of a crane: the camera snapped to where it is due, with its pivot.
void Dir_CamFrame(object oCam, float fDir, float fDist, float fPitch, float fHeight)
{
    Dir_Cam(oCam, fDir, fDist, fPitch, CAMERA_TRANSITION_TYPE_SNAP);
    SetCameraHeight(oCam, fHeight);
}

// A crane (jC, from director.py), every frame scheduled now, from the roll: frames scheduled later, a batch at a time,
// came late by however late their batch ran, a visible step at each batch. Each frame is worked out here from the
// crane's ends (no JSON read per frame), so a 120 s crane (director.py's limit) is well within one run's instructions.
void Dir_Crane(object oCam, json jC)
{
    float fT0 = Dir_JsonFloat(jC, "t0", 0.0), fT1 = Dir_JsonFloat(jC, "t1", 0.0);
    float fStep = Dir_JsonFloat(jC, "step", 0.1);
    float fDir0 = Dir_JsonFloat(jC, "dir0", 0.0), fTurn = Dir_JsonFloat(jC, "turn", 0.0);
    float fDist0 = Dir_JsonFloat(jC, "dist0", 10.0), fDistD = Dir_JsonFloat(jC, "dist1", 10.0) - fDist0;
    float fPitch0 = Dir_JsonFloat(jC, "pitch0", 70.0), fPitchD = Dir_JsonFloat(jC, "pitch1", 70.0) - fPitch0;
    float fH0 = Dir_JsonFloat(jC, "h0", 0.0), fHD = Dir_JsonFloat(jC, "h1", 0.0) - fH0;
    // A lift over the ground (director.py's clearance), frame by frame, added to the pivot.
    json jLift = JsonObjectGet(jC, "lift");
    int bLift = JsonGetType(jLift) == JSON_TYPE_ARRAY;
    int nFrames = FloatToInt((fT1 - fT0) / fStep + 0.5);
    float fN = IntToFloat(nFrames > 0 ? nFrames : 1);
    int i;
    for (i = 1; i <= nFrames; i++)
    {
        float fU = IntToFloat(i) / fN;
        float fE = fU * fU * (3.0 - 2.0 * fU);
        float fDir = fDir0 + fTurn * fE;
        if (fDir < 0.0) fDir += 360.0;
        else if (fDir >= 360.0) fDir -= 360.0;
        DelayCommand(fT0 + (fT1 - fT0) * fU, Dir_CamFrame(oCam, fDir, fDist0 + fDistD * fE, fPitch0 + fPitchD * fE,
            fH0 + fHD * fE + (bLift ? JsonGetFloat(JsonArrayGet(jLift, i - 1)) : 0.0)));
    }
}

// A lift (jL, from director.py): the pivot raised frame by frame where the eye would come too near the ground,
// scheduled from the roll as a crane's frames are. The camera's own moves (engine transitions) go on underneath.
void Dir_Lift(object oCam, json jL)
{
    float fT0 = Dir_JsonFloat(jL, "t0", 0.0), fStep = Dir_JsonFloat(jL, "step", 0.1);
    json jH = JsonObjectGet(jL, "h");
    int i;
    for (i = 0; i < JsonGetLength(jH); i++)
        DelayCommand(fT0 + fStep * IntToFloat(i), SetCameraHeight(oCam, JsonGetFloat(JsonArrayGet(jH, i))));
}

// A flight's camera move: one SetCameraFacing per key, at the transition speed director.py worked out, so the engine
// eases it frame by frame (a move set again every tick stepped).
void Dir_FlightCam(object oCam, json jCam)
{
    Dir_Cam(oCam, Dir_JsonFloat(jCam, "dir", 0.0), Dir_JsonFloat(jCam, "dist", 10.0), Dir_JsonFloat(jCam, "pitch", 70.0),
        Dir_JsonInt(jCam, "speed", 0));
}

// Fly: the carrier's legs as queued actions (each paced when it is due), and the camera's moves at their times.
void Dir_FlightGo(object oCam, object oCarrier, object oArea, json jShot)
{
    json jLegs = JsonObjectGet(jShot, "legs");
    float fRun = Dir_JsonFloat(jShot, "run", 11.0);
    float fLegAt = 0.0;
    vector vFrom = GetPosition(oCarrier);
    int i;
    for (i = 0; i < JsonGetLength(jLegs); i++)
    {
        json jLeg = JsonArrayGet(jLegs, i);
        float fWait = Dir_JsonFloat(jLeg, "wait", -1.0);
        if (fWait >= 0.0)
        {
            AssignCommand(oCarrier, ActionWait(fWait));
            fLegAt += fWait;
            continue;
        }
        json jTo = JsonObjectGet(jLeg, "to");
        location lTo = Dir_Ground(oArea, JsonGetFloat(JsonArrayGet(jTo, 0)), JsonGetFloat(JsonArrayGet(jTo, 1)));
        float fSecs = Dir_JsonFloat(jLeg, "secs", 2.0);
        // (the next leg's end and length, for a carrier that is early: none after a wait or at the end)
        json jNext = JsonArrayGet(jLegs, i + 1);
        json jNextTo = JsonObjectGet(jNext, "to");
        vector vNext = JsonGetType(jNextTo) == JSON_TYPE_ARRAY ?
            Vector(JsonGetFloat(JsonArrayGet(jNextTo, 0)), JsonGetFloat(JsonArrayGet(jNextTo, 1)), 0.0) : Vector();
        float fNext = JsonGetType(jNextTo) == JSON_TYPE_ARRAY ? Dir_JsonFloat(jNext, "secs", 0.0) : 0.0;
        AssignCommand(oCarrier, ActionForceMoveToLocation(lTo, TRUE, fSecs * 3.0 + 5.0));
        // The pace is worked out when the leg is due, from where the carrier really is: a carrier that lost time
        // (a detour, a slope) makes it up instead of falling further behind leg after leg.
        DelayCommand(fLegAt, Dir_PaceFor(oCarrier, vFrom, GetPositionFromLocation(lTo), vNext, fSecs, fNext, fRun));
        vFrom = GetPositionFromLocation(lTo);
        fLegAt += fSecs;
    }
    json jCams = JsonObjectGet(jShot, "cams");
    for (i = 1; i < JsonGetLength(jCams); i++)
    {
        json jCam = JsonArrayGet(jCams, i);
        DelayCommand(Dir_JsonFloat(jCam, "t", 0.0), Dir_FlightCam(oCam, jCam));
    }
    // Cranes, set frame by frame.
    json jCranes = JsonObjectGet(jShot, "cranes");
    for (i = 0; i < JsonGetLength(jCranes); i++)
        Dir_Crane(oCam, JsonArrayGet(jCranes, i));
    // Lifts over the ground, set frame by frame.
    json jLifts = JsonObjectGet(jShot, "lifts");
    for (i = 0; i < JsonGetLength(jLifts); i++)
        Dir_Lift(oCam, JsonArrayGet(jLifts, i));
}

// End a shot: free the camera and go on to the next one.
void Dir_Cut(object oCam, object oWalker, int nShot)
{
    vector vEnd = GetPosition(oWalker);
    // Where the walker ended: a flight's carrier that didn't reach its last key shows here.
    Dir_Log("CUT at " + FloatToString(vEnd.x, 0, 1) + "," + FloatToString(vEnd.y, 0, 1) + ","
        + FloatToString(vEnd.z, 0, 1));
    AttachCamera(oCam, OBJECT_INVALID);
    SetCameraHeight(oCam, 0.0);
    if (Dir_ShotString(Dir_Shot(nShot), "kind") == "scene")
    {
        AssignCommand(oCam, ClearAllActions(TRUE));
        SetCommandable(TRUE, oCam);
        Dir_Hide(oCam);
    }
    Dir_Pace(oCam, 0);
    Dir_Unlook(GetArea(oWalker));
    DestroyObject(GetLocalObject(oWalker, "DIRECTOR_ACTOR"), 1.0);
    DestroyObject(GetLocalObject(oWalker, "DIRECTOR_PIVOT"), 1.0);
    DestroyObject(oWalker, 1.0);
    DelayCommand(2.0, Dir_DoShot(oCam, nShot + 1));
}

// A spot's camera direction after fElapsed of fSeconds: one circle, from the shot's facing.
float Dir_SpotDir(json jShot, float fElapsed, float fSeconds)
{
    float fDir = JsonGetFloat(JsonObjectGet(jShot, "facing")) + 360.0 * fElapsed / fSeconds;
    while (fDir >= 360.0)
        fDir -= 360.0;
    return fDir;
}

// A circling camera over the next tick, a snap each frame (as a crane's): one transition a tick arrived early and
// held, a step a second on a long shot.
void Dir_Circle(object oCam, json jShot, float fElapsed, float fSeconds, float fDist, float fPitch)
{
    float fFrame = 1.0 / IntToFloat(DIRECTOR_CAM_FPS);
    int i;
    for (i = 0; i < DIRECTOR_CAM_FPS; i++)
    {
        float fT = IntToFloat(i) * fFrame;
        DelayCommand(fT, Dir_Cam(oCam, Dir_SpotDir(jShot, fElapsed + fT, fSeconds), fDist, fPitch,
            CAMERA_TRANSITION_TYPE_SNAP));
    }
}

// Every tick while rolling: walks follow the walker from behind, spots circle it once over the shot.
void Dir_Track(object oCam, object oWalker, int nShot, int bWalk, float fElapsed)
{
    float fSeconds = GetLocalFloat(GetModule(), "DIRECTOR_SECONDS");
    int bFlight = GetLocalInt(oWalker, "DIRECTOR_FLIGHT");
    // A flight lasts its own time (its last key and a second to settle), and its camera moves are already scheduled.
    if (bFlight)
        fSeconds = Dir_JsonFloat(Dir_Shot(nShot), "seconds", fSeconds) + 1.0;
    else if (Dir_ShotString(Dir_Shot(nShot), "kind") == "actor")
    {
        json jShot = Dir_Shot(nShot);
        fSeconds = Dir_JsonFloat(jShot, "seconds", fSeconds);
        if (Dir_ShotString(jShot, "camera") == "circle")
            Dir_Circle(oCam, jShot, fElapsed, fSeconds, Dir_JsonFloat(jShot, "distance", 6.0),
                Dir_JsonFloat(jShot, "pitch", 75.0));
        else
            Dir_Cam(oCam, Dir_ActorDir(jShot, fElapsed, fSeconds), Dir_JsonFloat(jShot, "distance", 6.0),
                Dir_JsonFloat(jShot, "pitch", 75.0), CAMERA_TRANSITION_TYPE_MEDIUM);
        Dir_Keep(oCam, Dir_ShotString(jShot, "camera") == "fixed" ? oWalker : GetLocalObject(oWalker, "DIRECTOR_ACTOR"));
        if (fElapsed >= fSeconds)
            Dir_Cut(oCam, oWalker, nShot);
        else
            DelayCommand(DIRECTOR_TICK, Dir_Track(oCam, oWalker, nShot, bWalk, fElapsed + DIRECTOR_TICK));
        return;
    }
    else if (Dir_ShotString(Dir_Shot(nShot), "kind") == "scene")
    {
        if (fElapsed >= fSeconds)
            Dir_Cut(oCam, oWalker, nShot);
        else
            DelayCommand(DIRECTOR_TICK, Dir_Track(oCam, oWalker, nShot, bWalk, fElapsed + DIRECTOR_TICK));
        return;
    }
    else if (bWalk)
        Dir_Cam(oCam, GetFacing(oWalker), DIRECTOR_WALK_DIST, DIRECTOR_WALK_PITCH, CAMERA_TRANSITION_TYPE_SLOW);
    else
        Dir_Circle(oCam, Dir_Shot(nShot), fElapsed, fSeconds, Dir_SpotDist(Dir_Shot(nShot)),
            Dir_SpotPitch(Dir_Shot(nShot)));
    Dir_Keep(oCam, oWalker);
    if ((GetLocalInt(oWalker, "DIRECTOR_DONE") && !bFlight) || fElapsed >= fSeconds)
    {
        Dir_Cut(oCam, oWalker, nShot);
        return;
    }
    DelayCommand(DIRECTOR_TICK, Dir_Track(oCam, oWalker, nShot, bWalk, fElapsed + DIRECTOR_TICK));
}

// How many stills director.py has saved, from the campaign database it writes (-1: none there).
int Dir_StillsSaved()
{
    sqlquery q = SqlPrepareQueryCampaign("director", "SELECT n FROM stills");
    return SqlStep(q) ? SqlGetInt(q, 0) : -1;
}

void Dir_Still(object oCam, object oWalker, int nShot, int nAngle);
void Dir_StillAsk(object oCam, object oWalker, int nShot, int nAngle);
void Dir_StillObjects(object oCam, int nAngle, location lAt);

// Still nAngle's camera: a flight's pose (its pivot too), else a spot's angle. Returns what was asked, for the log.
json Dir_StillCam(object oCam, json jShot, int nAngle)
{
    float fDir, fDist, fPitch, fLift = -1.0;
    json jPose = JsonArrayGet(JsonObjectGet(jShot, "poses"), nAngle);
    if (JsonGetType(jPose) == JSON_TYPE_OBJECT)
    {
        fDir = Dir_JsonFloat(jPose, "dir", 0.0);
        fDist = Dir_JsonFloat(jPose, "dist", 10.0);
        fPitch = Dir_JsonFloat(jPose, "pitch", 70.0);
        SetCameraHeight(oCam, Dir_JsonFloat(jPose, "pivot", 0.0));
        fLift = Dir_JsonFloat(jPose, "lift", -1.0);
    }
    else
    {
        fDir = Dir_SpotDir(jShot, IntToFloat(nAngle), IntToFloat(GetLocalInt(GetModule(), "DIRECTOR_STILLS")));
        fDist = Dir_SpotDist(jShot);
        fPitch = Dir_SpotPitch(jShot);
    }
    Dir_Cam(oCam, fDir, fDist, fPitch, CAMERA_TRANSITION_TYPE_SNAP);
    json jAsked = JsonObjectSet(JsonObject(), "direction", JsonFloat(fDir));
    jAsked = JsonObjectSet(jAsked, "distance", JsonFloat(fDist));
    // How far the pivot was raised to keep the eye over the ground (director.py's clearance).
    if (fLift >= 0.0)
        jAsked = JsonObjectSet(jAsked, "lift", JsonFloat(fLift));
    return JsonObjectSet(jAsked, "pitch", JsonFloat(fPitch));
}

// Hold the angle until director.py has saved its still (rendering may be far slower than real
// time), then go on to the next. The camera is set again every time: a slow client that is still
// loading the area may put it back where it was.
void Dir_StillWait(object oCam, object oWalker, int nShot, int nAngle, float fWaited)
{
    Dir_StillCam(oCam, Dir_Shot(nShot), nAngle);
    if (Dir_StillsSaved() >= GetLocalInt(GetModule(), "DIRECTOR_STILLS_ASKED"))
    {
        Dir_Still(oCam, oWalker, nShot, nAngle + 1);
        return;
    }
    if (fWaited >= 600.0)
    {
        Dir_Log("skip the rest of " + Dir_ShotString(Dir_Shot(nShot), "name") + ": no still saved in 10 minutes");
        Dir_Cut(oCam, oWalker, nShot);
        return;
    }
    DelayCommand(0.5, Dir_StillWait(oCam, oWalker, nShot, nAngle, fWaited + 0.5));
}

// Turn the camera to angle nAngle of the shot's DIRECTOR_STILLS and ask for its still.
void Dir_Still(object oCam, object oWalker, int nShot, int nAngle)
{
    object oModule = GetModule();
    int nStills = GetLocalInt(oModule, "DIRECTOR_STILLS");
    if (nAngle >= nStills)
    {
        Dir_Cut(oCam, oWalker, nShot);
        return;
    }
    json jPose = JsonArrayGet(JsonObjectGet(Dir_Shot(nShot), "poses"), nAngle);
    if (JsonGetType(jPose) != JSON_TYPE_OBJECT)
    {
        Dir_Keep(oCam, oWalker);
        Dir_StillAsk(oCam, oWalker, nShot, nAngle);
        return;
    }
    // A flight's still: the carrier, and the cameraman with it, jump to where the flight has them then; the still is
    // asked for once they are there.
    json jAt = JsonObjectGet(jPose, "at");
    location lAt = Dir_Ground(GetArea(oWalker), JsonGetFloat(JsonArrayGet(jAt, 0)), JsonGetFloat(JsonArrayGet(jAt, 1)));
    AssignCommand(oWalker, ClearAllActions());
    AssignCommand(oWalker, JumpToLocation(lAt));
    AssignCommand(oCam, ClearAllActions());
    AssignCommand(oCam, JumpToLocation(lAt));
    DelayCommand(0.5, Dir_StillAsk(oCam, oWalker, nShot, nAngle));
}

// Set still nAngle's camera and ask director.py for the still.
void Dir_StillAsk(object oCam, object oWalker, int nShot, int nAngle)
{
    object oModule = GetModule();
    json jAsked = Dir_StillCam(oCam, Dir_Shot(nShot), nAngle);
    SetLocalInt(oModule, "DIRECTOR_STILLS_ASKED", GetLocalInt(oModule, "DIRECTOR_STILLS_ASKED") + 1);
    object oArea = GetArea(oWalker);
    vector v = GetPosition(oWalker);
    json jWalker = JsonObjectSet(JsonObject(), "position",
        JsonArrayInsert(JsonArrayInsert(JsonArrayInsert(JsonArray(), JsonFloat(v.x)), JsonFloat(v.y)), JsonFloat(v.z)));
    jWalker = JsonObjectSet(jWalker, "facing", JsonFloat(GetFacing(oWalker)));
    json jStill = JsonObjectSet(JsonObject(), "area", JsonString(GetResRef(oArea)));
    jStill = JsonObjectSet(jStill, "area_tag", JsonString(GetTag(oArea)));
    jStill = JsonObjectSet(jStill, "walker", jWalker);
    object oPivot = GetLocalObject(oWalker, "DIRECTOR_PIVOT");
    if (GetIsObjectValid(oPivot))
    {
        v = GetPosition(oPivot);
        jStill = JsonObjectSet(jStill, "pivot",
            JsonArrayInsert(JsonArrayInsert(JsonArrayInsert(JsonArray(), JsonFloat(v.x)), JsonFloat(v.y)), JsonFloat(v.z)));
    }
    // The cameraman stands near the shot too, and the client draws things round the player (keyholing did).
    v = GetPosition(oCam);
    json jCam = JsonObjectSet(JsonObject(), "position",
        JsonArrayInsert(JsonArrayInsert(JsonArrayInsert(JsonArray(), JsonFloat(v.x)), JsonFloat(v.y)), JsonFloat(v.z)));
    jCam = JsonObjectSet(jCam, "facing", JsonFloat(GetFacing(oCam)));
    jStill = JsonObjectSet(jStill, "cameraman", JsonObjectSet(jCam, "area", JsonString(GetResRef(GetArea(oCam)))));
    jStill = JsonObjectSet(jStill, "asked", jAsked);
    Dir_StillObjects(oCam, nAngle, GetIsObjectValid(oPivot) ? GetLocation(oPivot) : GetLocation(oWalker));
    Dir_Log("STILL " + IntToString(nAngle) + " " + JsonDump(jStill));
    // The first angle's black lifts a little after it is asked for, so that director.py, reading the log, sees the
    // black even on a fast client.
    if (nAngle == 0)
        DelayCommand(2.0, StopFade(oCam));
    DelayCommand(0.5, Dir_StillWait(oCam, oWalker, nShot, nAngle, 0.5));
}

json Dir_Vector(vector v)
{
    return JsonArrayInsert(JsonArrayInsert(JsonArrayInsert(JsonArray(), JsonFloat(v.x)), JsonFloat(v.y)), JsonFloat(v.z));
}

// An int field of an ObjectToJson GFF (0 if it has none).
int Dir_GffInt(json jGff, string sField)
{
    return JsonGetInt(JsonObjectGet(JsonObjectGet(jGff, sField), "value"));
}

// A placeable, creature or door for --objects: not the cameraman or nwn-director's own.
int Dir_StillObject(object o, object oCam)
{
    int nType = GetObjectType(o);
    string sTag = GetTag(o);
    return (nType == OBJECT_TYPE_PLACEABLE || nType == OBJECT_TYPE_CREATURE || nType == OBJECT_TYPE_DOOR) && o != oCam
        && GetStringLeft(sTag, 8) != "DIRECTOR" && sTag != "DIR_TMP";
}

// --objects: each placeable, creature and door within DIRECTOR_OBJECTS m of lAt (but nwn-director's own and the
// cameraman) as an OBJECT line: director.py finds which are in the still and where (its model's appearance row).
void Dir_StillObjects(object oCam, int nAngle, location lAt)
{
    float fWithin = IntToFloat(GetLocalInt(GetModule(), "DIRECTOR_OBJECTS"));
    if (fWithin <= 0.0)
        return;
    // The nearest DIRECTOR_OBJECTS_MAX: the cut-off distance first, as the area's order is not by distance (in a
    // forest of placeable trees the cap would drop near ones). GetNearestObjectToLocation's nth repeats and skips
    // objects hundreds deep.
    object oArea = GetAreaFromLocation(lAt);
    json jDist = JsonArray();
    object o = GetFirstObjectInArea(oArea);
    while (GetIsObjectValid(o))
    {
        if (Dir_StillObject(o, oCam))
        {
            float fDist = GetDistanceBetweenLocations(GetLocation(o), lAt);
            if (fDist <= fWithin)
                jDist = JsonArrayInsert(jDist, JsonFloat(fDist));
        }
        o = GetNextObjectInArea(oArea);
    }
    if (JsonGetLength(jDist) > DIRECTOR_OBJECTS_MAX)
    {
        jDist = JsonArrayTransform(jDist, JSON_ARRAY_SORT_ASCENDING);
        fWithin = JsonGetFloat(JsonArrayGet(jDist, DIRECTOR_OBJECTS_MAX - 1));
    }
    int n;
    o = GetFirstObjectInArea(oArea);
    while (GetIsObjectValid(o) && n < DIRECTOR_OBJECTS_MAX)
    {
        int nType = GetObjectType(o);
        if (Dir_StillObject(o, oCam) && GetDistanceBetweenLocations(GetLocation(o), lAt) <= fWithin)
        {
            string sTag = GetTag(o);
            json j = JsonObjectSet(JsonObject(), "type", JsonString(nType == OBJECT_TYPE_PLACEABLE ? "placeable"
                : nType == OBJECT_TYPE_CREATURE ? "creature" : "door"));
            j = JsonObjectSet(j, "tag", JsonString(sTag));
            j = JsonObjectSet(j, "resref", JsonString(GetResRef(o)));
            j = JsonObjectSet(j, "name", JsonString(GetName(o)));
            j = JsonObjectSet(j, "position", Dir_Vector(GetPosition(o)));
            j = JsonObjectSet(j, "facing", JsonFloat(GetFacing(o)));
            j = JsonObjectSet(j, "scale", JsonFloat(GetObjectVisualTransform(o, OBJECT_VISUAL_TRANSFORM_SCALE)));
            if (nType == OBJECT_TYPE_CREATURE)
                j = JsonObjectSet(j, "appearance", JsonInt(GetAppearanceType(o)));
            else
            {
                // (no NWScript call gives a placeable's or door's appearance: their GFF does)
                json jGff = ObjectToJson(o);
                j = JsonObjectSet(j, "appearance", JsonInt(Dir_GffInt(jGff, "Appearance")));
                if (nType == OBJECT_TYPE_DOOR)
                    j = JsonObjectSet(j, "generic", JsonInt(Dir_GffInt(jGff, "GenericType")));
            }
            Dir_Log("OBJECT " + IntToString(nAngle) + " " + JsonDump(j));
            n++;
        }
        o = GetNextObjectInArea(oArea);
    }
}

// ROLL, then track: always in this order, so a recording never starts after its CUT.
void Dir_Action(object oCam, object oWalker, int nShot, int bWalk, string sName)
{
    Dir_Log("ROLL " + sName);
    Dir_LookRoll(oWalker, nShot, JsonObjectGet(Dir_Shot(nShot), "look"));
    if (!bWalk && GetLocalInt(GetModule(), "DIRECTOR_STILLS") > 0)
        Dir_Still(oCam, oWalker, nShot, 0);
    else
        DelayCommand(DIRECTOR_TICK, Dir_Track(oCam, oWalker, nShot, bWalk, DIRECTOR_TICK));
    // A flight's moves after the track: if scheduling them ran out of instructions, the shot still cuts. A flight's
    // stills stop at each pose instead.
    if (GetLocalInt(oWalker, "DIRECTOR_FLIGHT") && GetLocalInt(GetModule(), "DIRECTOR_STILLS") == 0)
        Dir_FlightGo(oCam, oWalker, GetArea(oWalker), Dir_Shot(nShot));
}

void Dir_Roll(object oCam, object oWalker, object oArea, int nShot)
{
    json jShot = Dir_Shot(nShot);
    // A dawn look: the client shows the dawn sky only as the clock runs into dawn, so it goes back a few seconds now,
    // with the cameraman in the area and nothing of the shot scheduled yet (SetTime runs pending DelayCommands).
    json jRunInto = JsonObjectGet(JsonObjectGet(jShot, "look"), "runInto");
    // A flight's nightfall: the same, so that night falls during the flight.
    if (JsonGetType(jRunInto) != JSON_TYPE_OBJECT)
        jRunInto = JsonObjectGet(jShot, "runInto");
    if (JsonGetType(jRunInto) == JSON_TYPE_OBJECT)
        SetTime(Dir_LookInt(jRunInto, "hour", 0), Dir_LookInt(jRunInto, "minute", 0),
            Dir_LookInt(jRunInto, "second", 0), 0);
    int bWalk = Dir_ShotString(jShot, "kind") == "walk";
    int bFlight = Dir_ShotString(jShot, "kind") == "flight";
    // A spot's event before its stills runs now, before anything of the shot is scheduled (its SetTime would run
    // them all at once), and the stills wait DIRECTOR_EVENT_DELAY for what it changed (weather, light) to show.
    int bStillEvent = GetLocalInt(GetModule(), "DIRECTOR_STILLS") > 0 && Dir_ShotString(jShot, "kind") == "spot"
        && Dir_ShotString(jShot, "event") != "";
    if (bStillEvent)
        Dir_Event(oWalker, oArea, jShot);
    // Stills: black until the camera is set (Dir_Still lifts it). A slow client can take seconds to move the
    // camera into place; the client does what the server says in order, so the first picture after the black has
    // it in place, and director.py waits for that.
    if (!bWalk && GetLocalInt(GetModule(), "DIRECTOR_STILLS") > 0)
        BlackScreen(oCam);
    if (Dir_ShotString(jShot, "kind") == "scene")
    {
        Dir_Unhide(oCam);
        DelayCommand(0.5, Dir_Event(oCam, oArea, jShot));
        DelayCommand(0.5, Dir_Action(oCam, oWalker, nShot, FALSE, Dir_ShotString(jShot, "name")));
        return;
    }
    SetCameraLimits(oCam, 1.0, 89.0, 1.0, 40.0);
    // A flight's camera passes over hills and trees on its planned path: collision would pull it in, in jumps.
    SetCameraFlags(oCam, (bFlight ? CAMERA_FLAG_DISABLE_COLLISION : CAMERA_FLAG_ENABLE_COLLISION)
        | CAMERA_FLAG_DISABLE_SHAKE | CAMERA_FLAG_DISABLE_SCROLL | CAMERA_FLAG_DISABLE_TURN | CAMERA_FLAG_DISABLE_TILT
        | CAMERA_FLAG_DISABLE_ZOOM);
    // A spot's camera follows its pivot, exactly where dir_load put it: the server moves a creature off the edge of
    // the walkmesh by up to a metre (a placeable stays put), and tools placing cameras need to know where it is.
    object oPivot = GetLocalObject(oWalker, "DIRECTOR_PIVOT");
    AttachCamera(oCam, GetIsObjectValid(oPivot) ? oPivot : oWalker, FALSE);
    // The pivot's height, set now and again before the roll: left at the default, or set only before the camera
    // was attached, some shots had it 1.25 m up and others 1.0 m (as a flight's first pivot, below).
    if (!bFlight)
    {
        SetCameraHeight(oCam, Dir_SpotPivot(jShot));
        DelayCommand(1.0, SetCameraHeight(oCam, Dir_SpotPivot(jShot)));
    }

    if (bFlight)
    {
        // The pivot is snapped now, before the roll (SetCameraHeight doesn't ease), as is the first key's camera.
        SetLocalInt(oWalker, "DIRECTOR_FLIGHT", TRUE);
        // A plot creature ignores movement speed decreases (measured: 50% and 80% slower changed nothing), and the
        // carrier is paced down as often as up: immortal instead.
        SetPlotFlag(oWalker, FALSE);
        SetImmortal(oWalker, TRUE);
        SetCameraHeight(oCam, Dir_JsonFloat(jShot, "pivot", 0.0));
        // Again just before the roll: the first flight of a run sometimes kept the default height (a client still
        // settling into the area it just loaded).
        DelayCommand(1.0, SetCameraHeight(oCam, Dir_JsonFloat(jShot, "pivot", 0.0)));
        Dir_Pace(oCam, 99);
        DelayCommand(0.5, Dir_FlightCam(oCam, JsonArrayGet(JsonObjectGet(jShot, "cams"), 0)));
    }
    else if (bWalk)
    {
        // Forced moves: a stop with no path to it doesn't end the walk; after a while the walker
        // is jumped there instead.
        json jStops = JsonObjectGet(jShot, "stops");
        int bRun = GetLocalInt(GetModule(), "DIRECTOR_RUN");
        location lFrom = GetLocation(oWalker);
        int i;
        for (i = 1; i < JsonGetLength(jStops); i++)
        {
            location lTo = Dir_Point(oArea, JsonArrayGet(jStops, i));
            float fTimeout = GetDistanceBetweenLocations(lFrom, lTo) / (bRun ? 3.0 : 1.4) + 10.0;
            AssignCommand(oWalker, ActionForceMoveToLocation(lTo, bRun, fTimeout));
            lFrom = lTo;
        }
        AssignCommand(oWalker, ActionDoCommand(SetLocalInt(oWalker, "DIRECTOR_DONE", TRUE)));
        // Face the first leg, so the take opens behind the walker.
        AssignCommand(oWalker, SetFacingPoint(GetPositionFromLocation(Dir_Point(oArea, JsonArrayGet(jStops, 1)))));
        DelayCommand(0.5, Dir_Cam(oCam, GetFacing(oWalker), DIRECTOR_WALK_DIST, DIRECTOR_WALK_PITCH,
            CAMERA_TRANSITION_TYPE_SNAP));
    }
    else if (Dir_ShotString(jShot, "kind") == "actor")
    {
        object oActor = GetLocalObject(oWalker, "DIRECTOR_ACTOR");
        if (Dir_ShotString(jShot, "camera") != "fixed")
            AttachCamera(oCam, oActor, FALSE);
        DelayCommand(0.5, Dir_Cam(oCam, Dir_ActorDir(jShot, 0.0, 1.0), Dir_JsonFloat(jShot, "distance", 6.0),
            Dir_JsonFloat(jShot, "pitch", 75.0), CAMERA_TRANSITION_TYPE_SNAP));
        DelayCommand(1.5, Dir_ActorSteps(oActor, oArea, JsonObjectGet(jShot, "steps")));
    }
    else
    {
        DelayCommand(0.5, Dir_Cam(oCam, Dir_SpotDir(jShot, 0.0, 1.0), Dir_SpotDist(jShot), Dir_SpotPitch(jShot),
            CAMERA_TRANSITION_TYPE_SNAP));
        if (Dir_ShotString(jShot, "event") != "" && !bStillEvent)
            DelayCommand(1.5 + DIRECTOR_EVENT_DELAY, Dir_Event(oWalker, oArea, jShot));
    }
    DelayCommand(1.5 + (bStillEvent ? DIRECTOR_EVENT_DELAY : 0.0),
        Dir_Action(oCam, oWalker, nShot, bWalk, Dir_ShotString(jShot, "name")));
}

void Dir_DoShot(object oCam, int nShot)
{
    json jShot = Dir_Shot(nShot);
    if (JsonGetType(jShot) != JSON_TYPE_OBJECT)
    {
        Dir_Log("END");
        return;
    }
    string sName = Dir_ShotString(jShot, "name");
    string sArea = Dir_ShotString(jShot, "area");
    object oArea = Dir_Area(sArea);
    if (!GetIsObjectValid(oArea))
    {
        Dir_Log("skip " + sName + ": no area " + sArea + " in the module");
        Dir_DoShot(oCam, nShot + 1);
        return;
    }
    if (Dir_ShotString(jShot, "kind") == "walk" && JsonGetLength(JsonObjectGet(jShot, "stops")) < 2)
    {
        Dir_Log("skip " + sName + ": nothing to walk between");
        Dir_DoShot(oCam, nShot + 1);
        return;
    }
    location lStart = Dir_Start(oArea, jShot);
    if (!GetIsObjectValid(GetAreaFromLocation(lStart)))
    {
        Dir_Log("skip " + sName + ": no object tagged " + Dir_ShotString(jShot, "tag") + " in " + sArea);
        Dir_DoShot(oCam, nShot + 1);
        return;
    }
    // Before the client is sent there: if it freezes loading the area, this says which.
    Dir_Log("SHOT " + sName + " in " + sArea);
    Dir_Set(oArea, jShot, lStart);
    // A flight's carrier walks at creaturespeed.2da row 8 (DM_Fast), paced up or down from there (director.py).
    object oWalker = Dir_Walker(lStart, Dir_ShotString(jShot, "kind") == "flight" ? 8 : -1);
    Dir_LookWalker(oWalker, JsonObjectGet(jShot, "look"));
    if (Dir_ShotString(jShot, "kind") == "spot")
    {
        object oPivot = CreateObject(OBJECT_TYPE_PLACEABLE, "plc_invisobj", lStart, FALSE, "DIRECTOR_PIVOT");
        SetObjectVisibleDistance(oPivot, 100.0);
        SetLocalObject(oWalker, "DIRECTOR_PIVOT", oPivot);
    }
    // An actor's walker marks the middle of its path, for a fixed camera.
    if (Dir_ShotString(jShot, "kind") == "actor")
    {
        SetLocalObject(oWalker, "DIRECTOR_ACTOR", Dir_Actor(lStart, jShot));
        AssignCommand(oWalker, JumpToLocation(Dir_Point(oArea, JsonObjectGet(jShot, "middle"))));
    }

    // The cameraman goes too; changing area detaches the camera, so it is attached once the area
    // has loaded. Meanwhile it steps into every encounter so they spawn (a PC entering sets one
    // off), then back to the start.
    AssignCommand(oCam, ClearAllActions(TRUE));
    AssignCommand(oCam, JumpToLocation(lStart));
    json jEnc = JsonObjectGet(jShot, "encounters");
    int nEnc = JsonGetLength(jEnc);
    int i;
    for (i = 0; i < nEnc; i++)
        DelayCommand(DIRECTOR_LOAD_TIME + 1.0 * i,
            AssignCommand(oCam, JumpToLocation(Dir_Point(oArea, JsonArrayGet(jEnc, i)))));
    DelayCommand(DIRECTOR_LOAD_TIME + 1.0 * nEnc, AssignCommand(oCam, JumpToLocation(lStart)));
    DelayCommand(DIRECTOR_LOAD_TIME + 4.0 + 1.0 * nEnc, Dir_Roll(oCam, oWalker, oArea, nShot));
}

void Dir_Wait(int nTries)
{
    object oPC = GetFirstPC();
    if (GetIsObjectValid(oPC) && GetIsObjectValid(GetArea(oPC)))
    {
        Dir_Log("cameraman in: " + GetName(oPC));
        Dir_Hide(oPC);
        DelayCommand(4.0, Dir_DoShot(oPC, 0));
        return;
    }
    if (nTries % 30 == 0)
        Dir_Log("waiting for the cameraman");
    DelayCommand(1.0, Dir_Wait(nTries + 1));
}

// Start the director once (run on the module, so it outlives the anchor). The first delayed
// command only runs once the module has finished loading and the server is running.
void Dir_Begin()
{
    object oModule = GetModule();
    if (GetLocalInt(oModule, "DIRECTOR_STARTED"))
        return;
    SetLocalInt(oModule, "DIRECTOR_STARTED", TRUE);
    DelayCommand(1.0, Dir_Log("module loaded"));
    DelayCommand(2.0, Dir_Wait(0));
}

void main()
{
    object oModule = GetModule();
    if (OBJECT_SELF != oModule)
    {
        // The anchor's spawn.
        AssignCommand(oModule, Dir_Begin());
        DestroyObject(OBJECT_SELF);
        return;
    }
    // The module's load: start (if the anchor hasn't), then the module's own load script, last,
    // so that if it aborts (a module built for NWNX or a database it doesn't have here) filming
    // still starts.
    Dir_Begin();
    string sOnLoad = GetLocalString(oModule, "DIRECTOR_ONLOAD");
    if (sOnLoad != "")
        ExecuteScript(sOnLoad, oModule);
}
