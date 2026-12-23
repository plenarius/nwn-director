// dir_live: nwn-director's script for a client you drive yourself (README.md, "A client you drive").
//
// `director.py client start` makes it the module's load script, or, for an nwn-module checkout, packs it under the name
// dir_load. `client run` writes NWScript into the campaign database "director" (table steps: n, code) and this runs each
// step on the player, saying so in the server log, which director.py reads:
//   "DIRECTOR: module loaded"     the server is ready for the client
//   "DIRECTOR: player in"         the player is in an area
//   "DIRECTOR: IN <area>"         the area it is in now
//   "DIRECTOR: STEP <n>"          step n starts; what it logs follows
//   "DIRECTOR: DONE <n>"          step n ran
//   "DIRECTOR: FAIL <n> <error>"  step n did not compile (the compiler's message)
//   "DIRECTOR: NUI {...}"         a NUI event, with a watched bind's new value; the module's own handler runs after it

const float DIR_TICK = 0.2; // seconds between looks at the steps table

void Dir_Log(string sMsg)
{
    WriteTimestampedLogEntry("DIRECTOR: " + sMsg);
}

void Dir_Nui()
{
    object oPC = NuiGetEventPlayer();
    int nToken = NuiGetEventWindow();
    string sType = NuiGetEventType();
    string sElement = NuiGetEventElement();
    json j = JsonObject();
    j = JsonObjectSet(j, "window", JsonString(NuiGetWindowId(oPC, nToken)));
    j = JsonObjectSet(j, "token", JsonInt(nToken));
    j = JsonObjectSet(j, "type", JsonString(sType));
    j = JsonObjectSet(j, "element", JsonString(sElement));
    j = JsonObjectSet(j, "index", JsonInt(NuiGetEventArrayIndex()));
    if (sType == "watch")
        j = JsonObjectSet(j, "value", NuiGetBind(oPC, nToken, sElement));
    j = JsonObjectSet(j, "payload", NuiGetEventPayload());
    // Logged first: the module's handler may close the window.
    Dir_Log("NUI " + JsonDump(j));
    string sHandler = GetLocalString(GetModule(), "DIRECTOR_ONNUI");
    if (sHandler != "")
        ExecuteScript(sHandler, OBJECT_SELF);
}

// One step a tick, so that each has a run's instructions to itself.
void Dir_Step(object oPC)
{
    object oModule = GetModule();
    sqlquery q = SqlPrepareQueryCampaign("director", "SELECT n, code FROM steps WHERE n > @n ORDER BY n LIMIT 1");
    SqlBindInt(q, "@n", GetLocalInt(oModule, "DIRECTOR_DONE"));
    if (!SqlStep(q))
        return;
    int n = SqlGetInt(q, 0);
    SetLocalInt(oModule, "DIRECTOR_DONE", n);
    Dir_Log("STEP " + IntToString(n));
    string sError = ExecuteScriptChunk(SqlGetString(q, 1), oPC, FALSE);
    Dir_Log(sError == "" ? "DONE " + IntToString(n) : "FAIL " + IntToString(n) + " " + sError);
}

void Dir_Tick(string sSelf)
{
    DelayCommand(DIR_TICK, Dir_Tick(sSelf));
    object oModule = GetModule();
    // Looked at each tick: a module's framework may set its own handler after its load.
    string sHandler = GetEventScript(oModule, EVENT_SCRIPT_MODULE_ON_NUI_EVENT);
    if (sHandler != sSelf)
    {
        SetLocalString(oModule, "DIRECTOR_ONNUI", sHandler);
        SetEventScript(oModule, EVENT_SCRIPT_MODULE_ON_NUI_EVENT, sSelf);
    }
    object oPC = GetFirstPC();
    if (!GetIsObjectValid(oPC))
    {
        DeleteLocalInt(oModule, "DIRECTOR_IN");
        return;
    }
    if (!GetIsObjectValid(GetArea(oPC)))
        return;
    if (!GetLocalInt(oModule, "DIRECTOR_IN"))
    {
        SetLocalInt(oModule, "DIRECTOR_IN", TRUE);
        Dir_Log("player in");
    }
    string sArea = GetResRef(GetArea(oPC));
    if (sArea != GetLocalString(oModule, "DIRECTOR_AREA"))
    {
        SetLocalString(oModule, "DIRECTOR_AREA", sArea);
        Dir_Log("IN " + sArea);
    }
    Dir_Step(oPC);
}

void main()
{
    if (GetCurrentlyRunningEvent() == EVENT_SCRIPT_MODULE_ON_NUI_EVENT)
    {
        Dir_Nui();
        return;
    }
    object oModule = GetModule();
    SqlStep(SqlPrepareQueryCampaign("director", "CREATE TABLE IF NOT EXISTS steps (n INTEGER PRIMARY KEY, code TEXT)"));
    string sSelf = GetScriptName();
    AssignCommand(oModule, DelayCommand(1.0, Dir_Log("module loaded")));
    AssignCommand(oModule, DelayCommand(1.0, Dir_Tick(sSelf)));
    // The module's own load script last: if it aborts (one built for NWNX or a database), this still runs.
    string sOnLoad = GetLocalString(oModule, "DIRECTOR_ONLOAD");
    if (sOnLoad != "")
        ExecuteScript(sOnLoad, oModule);
}
