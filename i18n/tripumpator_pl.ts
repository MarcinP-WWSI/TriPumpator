<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE TS>
<TS version="2.1" language="pl_PL">
<context>
    <name>PumpWindow</name>
    <message>
        <source>Pump</source>
        <translation>Pompa</translation>
    </message>
    <message>
        <source>Pump name</source>
        <translation>Nazwa pompy</translation>
    </message>
    <message>
        <source>Direction:</source>
        <translation>Kierunek:</translation>
    </message>
    <message>
        <source>Rate:</source>
        <translation>Rate:</translation>
    </message>
    <message>
        <source>Target:</source>
        <translation>Target:</translation>
    </message>
    <message>
        <source>Diameter:</source>
        <translation>Średnica:</translation>
    </message>
    <message>
        <source>Force:</source>
        <translation>Siła:</translation>
    </message>
    <message>
        <source>Start</source>
        <translation>Start</translation>
    </message>
    <message>
        <source>Stop</source>
        <translation>Stop</translation>
    </message>
    <message>
        <source>Purge</source>
        <translation>Purge</translation>
    </message>
    <message>
        <source>Dispensed:</source>
        <translation>Dozowanie:</translation>
    </message>
    <message>
        <source>from pump</source>
        <translation>z pompy</translation>
    </message>
    <message>
        <source>estimate</source>
        <translation>szacunkowa</translation>
    </message>
    <message>
        <source>Reset</source>
        <translation>Zeruj</translation>
    </message>
    <message>
        <source>Set</source>
        <translation>Ustaw</translation>
    </message>
    <message>
        <source>Continuous</source>
        <translation>Ciągły</translation>
    </message>
    <message>
        <source>Volume</source>
        <translation>Objętość</translation>
    </message>
    <message>
        <source>Time</source>
        <translation>Czas</translation>
    </message>
</context>
<context>
    <name>DeviceWindow</name>
    <message>
        <source>Pump {} — {}</source>
        <translation>Pompa {} — {}</translation>
    </message>
    <message>
        <source>⚠ ALARM: {}</source>
        <translation>⚠ ALARM: {}</translation>
    </message>
    <message>
        <source>continuous</source>
        <translation>ciągła</translation>
    </message>
    <message>
        <source>pump unavailable (queue dead)</source>
        <translation>pompa niedostępna (martwa kolejka)</translation>
    </message>
    <message>
        <source>Purge = full speed in the current direction. Continue?</source>
        <translation>Purge = pełna prędkość w bieżącym kierunku. Kontynuować?</translation>
    </message>
    <message>
        <source>&lt;b&gt;Manufacturer recommendations&lt;/b&gt; (Harvard):
&lt;br&gt;&lt;b&gt;plastic&lt;/b&gt; ≤20 ml ~50%, &gt;20 ml ~100%
&lt;br&gt;&lt;b&gt;glass/glass&lt;/b&gt; ≤20 ml 20–30%, &gt;20 ml 30–50%
&lt;br&gt;&lt;b&gt;glass/plastic&lt;/b&gt; ≤250 µl 30%, ≤5 ml 50%
&lt;br&gt;&lt;b&gt;steel&lt;/b&gt; 100%.
&lt;br&gt;&lt;b&gt;Minimum ~20% (mechanism friction).&lt;/b&gt;
&lt;br&gt;&lt;b&gt;Glass syringes = LOW value!&lt;/b&gt; &lt;br&gt;</source>
        <translation>&lt;b&gt;Zalecenia producenta&lt;/b&gt; (Harvard):
&lt;br&gt;&lt;b&gt;plastik&lt;/b&gt; ≤20 ml ~50%, &gt;20 ml ~100%
&lt;br&gt;&lt;b&gt;szkło/szkło&lt;/b&gt; ≤20 ml 20–30%, &gt;20 ml 30–50%
&lt;br&gt;&lt;b&gt;szkło/plastik&lt;/b&gt; ≤250 µl 30%, ≤5 ml 50%
&lt;br&gt;&lt;b&gt;stal&lt;/b&gt; 100%.
&lt;br&gt;&lt;b&gt;Minimum ~20% (tarcie mechanizmu).&lt;/b&gt;
&lt;br&gt;&lt;b&gt;Szklane strzykawki = NISKA wartość!&lt;/b&gt; &lt;br&gt;</translation>
    </message>
    <message>
        <source>Collapse/expand the setting fields.
Current values, dispensing and controls stay visible.</source>
        <translation>Zwiń/rozwiń pola ustawiania.
Aktualne wartości, dozowanie i stery zostają widoczne.</translation>
    </message>
    <message>
        <source>The pump's counter (authoritative; units auto-scaled)</source>
        <translation>Licznik pompy (autorytatywny; jednostki auto-skalowane)</translation>
    </message>
    <message>
        <source>Local estimate: set rate × time.
Knows no purge speed (underestimates); divergence from
the pump counter = stall / purge / a lost command.</source>
        <translation>Szacunek lokalny: ustawiony rate × czas.
Nie zna prędkości purge (zaniża); rozjazd z licznikiem
pompy = stall / purge / zgubiona komenda.</translation>
    </message>
</context>
<context>
    <name>MainPanel</name>
    <message>
        <source>TriPumpator — main panel</source>
        <translation>TriPumpator — panel główny</translation>
    </message>
    <message>
        <source>Online: 0/0</source>
        <translation>Online: 0/0</translation>
    </message>
    <message>
        <source>Online: {}/{}</source>
        <translation>Online: {}/{}</translation>
    </message>
    <message>
        <source>▶ START all</source>
        <translation>▶ START wszystkie</translation>
    </message>
    <message>
        <source>■ STOP all</source>
        <translation>■ STOP wszystkie</translation>
    </message>
    <message>
        <source>End session</source>
        <translation>Zakończ sesję</translation>
    </message>
    <message>
        <source>⚙ Programator</source>
        <translation>⚙ Programator</translation>
    </message>
    <message>
        <source>Worst communication interval per pump + a suggested SAF.
Measure under full load (all pumps + a procedure).</source>
        <translation>Najgorszy interwał komunikacji per pompa + sugerowany SAF.
Badaj przy pełnym obciążeniu (wszystkie pompy + procedura).</translation>
    </message>
    <message>
        <source>✓ Continue</source>
        <translation>✓ Kontynuuj</translation>
    </message>
    <message>
        <source>Clear the failure banner and allow a restart.</source>
        <translation>Ukryj banner awarii i pozwól na restart.</translation>
    </message>
    <message>
        <source>#</source>
        <comment>table header</comment>
        <translation>#</translation>
    </message>
    <message>
        <source>Model</source>
        <translation>Model</translation>
    </message>
    <message>
        <source>Link</source>
        <translation>Link</translation>
    </message>
    <message>
        <source>State</source>
        <translation>Stan</translation>
    </message>
    <message>
        <source>Direction</source>
        <translation>Kierunek</translation>
    </message>
    <message>
        <source>Rate</source>
        <translation>Rate</translation>
    </message>
    <message>
        <source>Dispensed</source>
        <translation>Dozowane</translation>
    </message>
    <message>
        <source>Alarm</source>
        <translation>Alarm</translation>
    </message>
    <message>
        <source>running</source>
        <translation>pracuje</translation>
    </message>
    <message>
        <source>stopped</source>
        <translation>stop</translation>
    </message>
</context>
<context>
    <name>Session</name>
    <message>
        <source>Session already started</source>
        <translation>Sesja już wystartowana</translation>
    </message>
    <message>
        <source>Safety probe — worst interval of successful exchanges:</source>
        <translation>Safety probe — najgorszy interwał udanych wymian:</translation>
    </message>
    <message>
        <source>pump</source>
        <translation>pompa</translation>
    </message>
    <message>
        <source>model</source>
        <translation>model</translation>
    </message>
    <message>
        <source>max gap</source>
        <translation>maks. przerwa</translation>
    </message>
    <message>
        <source>suggested SAF</source>
        <translation>sugerowany SAF</translation>
    </message>
    <message>
        <source>Suggested safety_timer = max(2 × {g:.2f}s, 5) = {s:.0f} s</source>
        <translation>Sugerowany safety_timer = max(2 × {g:.2f}s, 5) = {s:.0f} s</translation>
    </message>
    <message>
        <source>Pump {} failure: {}</source>
        <translation>AWARIA pompy {}: {}</translation>
    </message>
    <message>
        <source>SAFETY: disabled by the safety timer (SAF)</source>
        <translation>SAFETY: wyłączona przez safety timer (SAF)</translation>
    </message>
    <message>
        <source>Safety probe</source>
        <translation>Safety probe</translation>
    </message>
</context>
<context>
    <name>SelectorWindow</name>
    <message>
        <source>TriPumpator — station setup</source>
        <translation>TriPumpator — konfiguracja stanowiska</translation>
    </message>
    <message>
        <source>One row = one pump. The demo model needs no COM port. Setup = start values (diameter/force) sent after the session starts.</source>
        <translation>Wiersz = jedna pompa. Model demo nie wymaga portu COM. Setup = wartości startowe (średnica/siła) wysyłane po starcie sesji.</translation>
    </message>
    <message>
        <source>Safety timer [s]:</source>
        <translation>Safety timer [s]:</translation>
    </message>
    <message>
        <source>Time without communication after which the pump stops itself (AL-1000: SAF).</source>
        <translation>Czas bez komunikacji, po którym pompa sama się zatrzymuje (AL-1000: SAF).</translation>
    </message>
    <message>
        <source>AL-1000 Safe Mode (CRC16)</source>
        <translation>AL-1000 Safe Mode (CRC16)</translation>
    </message>
    <message>
        <source>Safe Mode: CRC16 frames, auto-alarms, SAF watchdog.
The pump stops itself on communication loss.
Alarm acknowledgement requires a Safe frame (we speak CRC).
Until hardware tests pass: OFF recommended.</source>
        <translation>Safe Mode: ramki CRC16, auto-alarmy, watchdog SAF.
Pompa sama się zatrzyma przy utracie komunikacji.
Potwierdzenie alarmu wymaga ramki Safe (mówimy w CRC).
Do czasu testów sprzętowych: zalecane OFF.</translation>
    </message>
    <message>
        <source>Refresh [s]:</source>
        <translation>Odświeżanie [s]:</translation>
    </message>
    <message>
        <source>Pump POLL period: how often the panels get a fresh status/dispensed value.
Smaller = livelier, more port traffic.
0.25 s = recommended for 19200 baud.</source>
        <translation>Okres POLL-owania pomp: jak często panele dostają świeży status/dozowanie.
Mniejsze = żywiej, częstszy ruch na porcie.
0.25 s = zalecane dla 19200 baud.</translation>
    </message>
    <message>
        <source>+ Add pump</source>
        <translation>+ Dodaj pompę</translation>
    </message>
    <message>
        <source>Refresh ports</source>
        <translation>Odśwież porty</translation>
    </message>
    <message>
        <source>▶ Start session</source>
        <translation>▶ Uruchom sesję</translation>
    </message>
    <message>
        <source>Add at least one pump.</source>
        <translation>Dodaj przynajmniej jedną pompę.</translation>
    </message>
    <message>
        <source>{}: select a COM port for this model.</source>
        <translation>{}: wybierz port COM dla tego modelu.</translation>
    </message>
    <message>
        <source>Port {} is already assigned to another pump.</source>
        <translation>Port {} jest już przypisany innej pompie.</translation>
    </message>
    <message>
        <source>Configuration</source>
        <translation>Konfiguracja</translation>
    </message>
    <message>
        <source>WPI AL-1000</source>
        <translation>WPI AL-1000</translation>
    </message>
    <message>
        <source>Harvard Pump 11 Elite</source>
        <translation>Harvard Pump 11 Elite</translation>
    </message>
    <message>
        <source>Demo pump (simulator)</source>
        <translation>Pompa demo (symulator)</translation>
    </message>
</context>
<context>
    <name>ProgramatorWindow</name>
    <message>
        <source>TriPumpator — Programator</source>
        <translation>TriPumpator — Programator</translation>
    </message>
    <message>
        <source>ready</source>
        <translation>gotowy</translation>
    </message>
    <message>
        <source>+ Loop</source>
        <translation>+ Pętla</translation>
    </message>
    <message>
        <source>Commands:</source>
        <translation>Komendy:</translation>
    </message>
    <message>
        <source>Condition…</source>
        <translation>Warunek…</translation>
    </message>
    <message>
        <source>Procedure:</source>
        <translation>Procedura:</translation>
    </message>
    <message>
        <source>Edit</source>
        <translation>Edytuj</translation>
    </message>
    <message>
        <source>Delete</source>
        <translation>Usuń</translation>
    </message>
    <message>
        <source>▶ Run</source>
        <translation>▶ Uruchom</translation>
    </message>
    <message>
        <source>■ Stop</source>
        <translation>■ Stop</translation>
    </message>
    <message>
        <source>💾 Save</source>
        <translation>💾 Zapisz</translation>
    </message>
    <message>
        <source>📂 Load</source>
        <translation>📂 Wczytaj</translation>
    </message>
    <message>
        <source>; …(+{})</source>
        <translation>; …(+{})</translation>
    </message>
    <message>
        <source>stop the procedure before saving</source>
        <translation>zatrzymaj procedurę przed zapisem</translation>
    </message>
    <message>
        <source>stop the procedure before loading</source>
        <translation>zatrzymaj procedurę przed wczytaniem</translation>
    </message>
    <message>
        <source>Save procedure</source>
        <translation>Zapisz procedurę</translation>
    </message>
    <message>
        <source>Procedures</source>
        <translation>Procedury</translation>
    </message>
    <message>
        <source>All files</source>
        <translation>Wszystkie</translation>
    </message>
    <message>
        <source>saved: {}</source>
        <translation>zapisano: {}</translation>
    </message>
    <message>
        <source>Load procedure</source>
        <translation>Wczytaj procedurę</translation>
    </message>
    <message>
        <source>loaded: {} ({})</source>
        <translation>wczytano: {} ({})</translation>
    </message>
    <message>
        <source>Step {}/{}: {}</source>
        <translation>Krok {}/{}: {}</translation>
    </message>
    <message>
        <source>finished</source>
        <translation>zakończono</translation>
    </message>
    <message>
        <source>stopped</source>
        <translation>przerwano</translation>
    </message>
    <message>
        <source>Select IviumSoft measurement file</source>
        <translation>Wybierz plik pomiaru IviumSoft</translation>
    </message>
    <message>
        <source>IviumSoft measurements (*.imf);;All files (*)</source>
        <translation>Pomiary IviumSoft (*.imf);;Wszystkie (*)</translation>
    </message>
</context>
<context>
    <name>_StepDialog</name>
    <message>
        <source>Step</source>
        <translation>Krok</translation>
    </message>
    <message>
        <source>Loop repetitions:</source>
        <translation>Powtórzenia pętli:</translation>
    </message>
    <message>
        <source>Condition:</source>
        <translation>Warunek:</translation>
    </message>
    <message>
        <source>— measurement (no pump) —</source>
        <translation>— pomiar (bez pompy) —</translation>
    </message>
    <message>
        <source>pump {}</source>
        <translation>pompa {}</translation>
    </message>
    <message>
        <source>Pump:</source>
        <translation>Pompa:</translation>
    </message>
    <message>
        <source>Timeout [s]:</source>
        <translation>Timeout [s]:</translation>
    </message>
    <message>
        <source>On timeout:</source>
        <translation>Po timeout:</translation>
    </message>
    <message>
        <source>.imf file:</source>
        <translation>Plik .imf:</translation>
    </message>
    <message>
        <source>Pumps:</source>
        <translation>Pompy:</translation>
    </message>
    <message>
        <source>all</source>
        <translation>wszystkie</translation>
    </message>
    <message>
        <source>pump {} ({})</source>
        <translation>pompa {} ({})</translation>
    </message>
    <message>
        <source>dispensed volume threshold (mL/µL)</source>
        <translation>próg dozowanej objętości (mL/µL)</translation>
    </message>
    <!-- labels komend/warunków: core/proc/steps (CORE) — poniżej w kontekście core -->
</context>
<context>
    <name>core</name>
    <message>
        <source>Start pumps</source>
        <translation>Start pomp</translation>
    </message>
    <message>
        <source>Stop pumps</source>
        <translation>Stop pomp</translation>
    </message>
    <message>
        <source>Purge</source>
        <translation>Purge</translation>
    </message>
    <message>
        <source>Set rate</source>
        <translation>Ustaw rate</translation>
    </message>
    <message>
        <source>Set direction</source>
        <translation>Ustaw kierunek</translation>
    </message>
    <message>
        <source>Target: volume</source>
        <translation>Target: objętość</translation>
    </message>
    <message>
        <source>Target: time</source>
        <translation>Target: czas</translation>
    </message>
    <message>
        <source>Set diameter</source>
        <translation>Ustaw średnicę</translation>
    </message>
    <message>
        <source>Set force</source>
        <translation>Ustaw siłę</translation>
    </message>
    <message>
        <source>Reset counters</source>
        <translation>Zeruj liczniki</translation>
    </message>
    <message>
        <source>Wait</source>
        <translation>Czekaj</translation>
    </message>
    <message>
        <source>Start measurement (IviumSoft)</source>
        <translation>Start pomiaru (IviumSoft)</translation>
    </message>
    <message>
        <source>pump stopped</source>
        <translation>pompa zatrzymana</translation>
    </message>
    <message>
        <source>pump running</source>
        <translation>pompa włączona</translation>
    </message>
    <message>
        <source>dispensed &gt;=</source>
        <translation>dozowane &gt;=</translation>
    </message>
    <message>
        <source>alarm active</source>
        <translation>alarm aktywny</translation>
    </message>
    <message>
        <source>measurement running</source>
        <translation>pomiar rozpoczęty</translation>
    </message>
    <message>
        <source>measurement finished</source>
        <translation>pomiar zakończony</translation>
    </message>
</context>
<context>
    <name>al1000</name>
    <message>
        <source>AL-1000: no response to {text!r}</source>
        <translation>AL-1000: brak odpowiedzi na {text!r}</translation>
    </message>
    <message>
        <source>AL-1000[safe]: no response to {text!r}</source>
        <translation>AL-1000[safe]: brak odpowiedzi na {text!r}</translation>
    </message>
    <message>
        <source>command rejected</source>
        <translation>komenda odrzucona</translation>
    </message>
    <message>
        <source>pump in alarm state: {}</source>
        <translation>pompa w stanie alarmu: {}</translation>
    </message>
    <message>
        <source>'STP': [NA], but the pump is still running (status {})</source>
        <translation>'STP': [NA], ale pompa nadal biegnie (status {})</translation>
    </message>
    <message>
        <source>negative value: {}</source>
        <translation>wartość ujemna: {}</translation>
    </message>
    <message>
        <source>value {} does not fit the pump format (max 4 digits)</source>
        <translation>wartość {} nie mieści się w formacie pompy (max 4 cyfry)</translation>
    </message>
    <message>
        <source>unknown unit: {}</source>
        <translation>nieznana jednostka: {}</translation>
    </message>
    <message>
        <source>direction: {}</source>
        <translation>kierunek: {}</translation>
    </message>
    <message>
        <source>volume unit: {}</source>
        <translation>jednostka objętości: {}</translation>
    </message>
    <message>
        <source>SAF out of range {}-{}s: {}</source>
        <translation>SAF poza zakresem {}-{}s: {}</translation>
    </message>
    <message>
        <source>rate {} {} out of range for syringe Ø{} mm: </source>
        <translation>rate {} {} poza zakresem dla strzykawki Ø{} mm: </translation>
    </message>
</context>
<context>
    <name>p11</name>
    <message>
        <source>Pump 11: no response to {cmd!r}</source>
        <translation>Pump 11: brak odpowiedzi na {cmd!r}</translation>
    </message>
    <message>
        <source>response without a prompt: {}</source>
        <translation>odpowiedź bez promptu: {}</translation>
    </message>
    <message>
        <source>missing version line</source>
        <translation>brak linii wersji</translation>
    </message>
    <message>
        <source>unknown unit: {}</source>
        <translation>nieznana jednostka: {}</translation>
    </message>
    <message>
        <source>direction: {}</source>
        <translation>kierunek: {}</translation>
    </message>
    <message>
        <source>unit: {}</source>
        <translation>jednostka: {}</translation>
    </message>
    <message>
        <source>force out of range {}-{}%: {}</source>
        <translation>siła poza zakresem {}-{}%: {}</translation>
    </message>
</context>
<context>
    <name>main</name>
    <message>
        <source>Failed to start the session:
{}</source>
        <translation>Nie udało się wystartować sesji:
{}</translation>
    </message>
</context>
</TS>