# AI hill climbing w Nestrze
**Projekt wydania 0.26.0 (29) · 19 grudnia 2026 · punkt odniesienia 582fa2a**

**Status projektu** — Astra i Neon zatwierdziły projekt w końcowej rundzie NEGOTIATE (2/2). Implementacja eksperymentalna jest w trakcie weryfikacji. Porównanie żywych agentów przy równym budżecie pozostaje otwarte.

Właściciel określa wynik, którego potrzebuje, i limit pracy. Nestra sprawdza stan początkowy, testuje po jednej zmianie i buduje kolejną próbę na najlepszej wersji, która przeszła wszystkie kontrole. Właściciel widzi również porażki i koszt eksperymentów. Przedmiotem optymalizacji jest kod jednego projektu. Wagi modeli pozostają bez zmian.

[Interaktywny przykład wykresów](hill-climbing-demo.html) używa danych fikcyjnych. Zakres implementacji opisuje [instrukcja uruchomienia](../hill-climbing.md), a [wyniki pomiarów offline](../../benchmarks/climb_pilot_results.md) dotyczą zestawów testowych.

## 1. Od polecenia do wyniku

> Przyspiesz otwieranie listy do 500 ms. Masz 30 minut. Wszystkie wpisy mają pozostać widoczne.

1. W czacie projektu Nestra od razu używa wybranego projektu i Maca. W General pyta o projekt tylko przy niejednoznaczności. Pytanie o działanie funkcji otwiera objaśnienie. Zwykła prośba o poprawkę zachowuje dotychczasowy tryb.
2. Host sprawdza repozytorium tylko do odczytu i proponuje kartę **Optymalizacja**. Widać projekt, co mierzymy, co oznacza sukces, jakie funkcje muszą pozostać sprawne, gdzie wolno zmieniać kod, autorów, limit prób, czasu i kosztu. „Daj im tylko 15 minut” aktualizuje kartę i jej skrót. Polski i angielski korzystają z tych samych akcji.
3. Jeżeli nie ma wiarygodnego pomiaru, karta proponuje osobne zadanie **Przygotuj pomiar** na rzeczywistych przykładach. Jego wynikiem jest powtarzalny test z raportem rozrzutu. Uruchomienie eksperymentów wymaga później zatwierdzenia ich własnego planu. Przy ocenie wyglądu można przygotować anonimowe A/B do decyzji człowieka.
4. Jedna zgoda Face ID lub lokalne zatwierdzenie w CLI obejmuje całą misję w ustalonych granicach. Czat, iPhone, Mission Control i CLI sterują tym samym przebiegiem. „Jak idzie?”, „Pokaż próby Neona”, „Dlaczego odrzuciliście trzecią zmianę?” korzystają z dziennika. Odpowiedź o stanie pokazuje czas ostatniej aktualizacji.
5. „Wstrzymaj”, „Wznów”, „Zakończ i sprawdź najlepszą wersję” lub „Anuluj” kierują właściciela do odpowiedniej akcji w rozmowie. Host sprawdza uprawnienia, identyfikator misji i wersję stanu. Polecenia zmieniające stan wymagają świadomego potwierdzenia. Pauza przerywa bieżącą pracę na bezpiecznej granicy i nie przedłuża czasu. Anulowanie zatrzymuje procesy, zachowuje historię i nie uruchamia dalszych testów.
6. Na końcu użytkownik dostaje werdykt, wykres, koszt i porównanie zmian względem wersji początkowej. Może zachować sprawdzoną gałąź do przeglądu albo odrzucić propozycję. Włączenie do głównej gałęzi i wydanie pozostają osobnymi decyzjami.

## 2. Co właściciel widzi na żywo

| Widok | Odpowiada na pytanie | Zachowanie |
|---|---|---|
| Karta w czacie iPhone’a | Czy nadal robią postępy? | Start → najlepszy wynik roboczy, cel, mały wykres schodkowy, bieżący autor i etap, pasek czasu, liczba prób i czas od ostatniej poprawy. Dotknięcie otwiera szczegóły bieżącej misji. |
| Szczegóły misji i Mission Control | Które próby były lepsze i co odpadło? | Oś X to numer próby lub czas, Y to metryka z jednostką i kierunkiem. Schodki pokazują zaakceptowane wyniki, przerywana linia cel. Każda próba ma punkt autora. Kształt rozróżnia agentów, wypełnienie decyzję, krzyżyk błąd testu. Braki pomiaru i awarie środowiska mają osobny pas z opisem. |
| Szczegóły punktu | Co zrobił agent? | Krótka hipoteza, autor, wynik, zmiana względem poprzedniej najlepszej wersji, rozrzut, czas, testy, powód decyzji, rozmiar zmiany i recenzent. Wybór autora podświetla punkty, zachowując rzeczywistą historię całej misji. |
| Wkład agentów | Kto uzyskał poprawę i za jaki koszt? | Słupki sumy zysku, mediana zysku z przyjętych prób, przyjęte / rozstrzygnięte, liczba wszystkich rozpoczętych, błędów środowiska i przerwanych prób, czas oraz udział w czasie. Osobno rola recenzenta, zakwestionowane zmiany i potwierdzone problemy. |
| Historia i poranny raport | Czy efekt się utrzymał? | Wynik końcowego sprawdzenia, wynik początkowy i roboczy, powód zakończenia, koszt oraz następna decyzja. Historia pokazuje też misje bez poprawy. Porównania między misjami wyłącznie dla tej samej definicji pomiaru, zbioru i środowiska. |

**Jak czytać liczby.** Zysk autora to suma zmian zachowanego wyniku przypisanych jego przyjętym próbom, z odwróceniem znaku dla minimalizacji. W ramach misji suma wkładów musi odpowiadać różnicy start → najlepszy wynik roboczy. Odrzucone próby dają zero. Test, który ujawnił błąd kandydata, wchodzi do mianownika rozstrzygniętych prób, awaria laboratorium i anulowanie pozostają osobno. Przy zerowym mianowniku wyświetlamy „brak danych”. Pokazujemy wersję modelu i liczbę prób. Kolejność oraz trudność zadań wpływają na wkład, więc wyniki opisują konkretną misję. Nie wyłaniamy globalnego zwycięzcy.

**Przykład symulowany.** Start 840 ms. Próba 3 osiąga 460 ms, ale gubi 12 pozycji. Zostaje 690 ms. Próba 4 poprawia czas o 9 ms przy wymaganych 20 ms i także odpada. Próba 6 kończy się błędem aplikacji bez pomiaru. Dopiero próba 8 osiąga poprawne 488 ms. Astra wnosi 220 ms w 3 z 4 prób, Neon 132 ms w 2 z 4. Każdy zużywa 12 minut wraz z testami. Pomiar początkowy i kontrola końcowa zajmują łącznie 5 minut. Dane z osobnego sprawdzenia końcowego nie zmieniają wkładu autorów.

## 3. Kontrakt jednej misji

Wprowadzamy `schema_version: "0.7"` i `plan_kind: "hill_climb"` dla pojedynczej fazy optymalizacji. W próbie na 582fa2a funkcja `normalize_and_validate_plan` pomijała dodatkowe pole `climb` w planach 0.6 i 1. Hash z tym polem i bez niego był identyczny. Starszy host odrzuca 0.7. Nowy obsługuje zwykłe plany bez zmian i odrzuca dopisanie ustawień optymalizacji do starego formatu. Klient sprawdza zdolność hosta i proponuje aktualizację, jeśli jej brakuje.

| Element zatwierdzany przed startem | Przykład |
|---|---|
| Tożsamość | Mac, projekt i UID rejestracji, SHA wersji początkowej, identyfikator misji i jednorazowe ID zgody |
| Cel | Czas otwierania listy w ms, minimum, cel ≤ 500, wymagany zysk ≥ 20 ms, profil i reguły próbkowania |
| Kontrole | Kompletność i kolejność, brak awarii, dotychczasowe testy, chronione ścieżki i przepływy użytkownika |
| Pomiar | Wersja programu mierzącego, zależności, wejścia, środowisko, odcisk osobnego zbioru końcowego |
| Granice | Dozwolone pliki, autorzy i zasady zastępstw, niezależny recenzent, sesje, próby, czas, termin, limit przestoju, koszty, rezerwa na koniec |

Host wylicza `objective_sha256` z pełnej definicji celu, wejść, kontroli i procedury pomiaru. `plan_sha256` obejmuje także ten skrót oraz wszystkie granice. Zgoda `decide` wiąże oba skróty z tożsamością. Host ponawia walidację przy starcie i wznowieniu. Zmiana zatwierdzonego kontraktu wymaga nowej zgody. Utrata uprawnień, zmiana rejestracji lub podmiana profilu wstrzymuje wykonanie. Model może zaproponować identyfikator profilu. Tylko host dobiera program i parametry.

Do `ready` kwalifikują się wyłącznie zarejestrowane, sprawdzone profile hosta, np. zgodność odpowiedzi na ustalonym zestawie lub mierzony z zewnątrz czas. Każda kontrola także podlega bramce wykonania. Nowe skrypty i dowolne polecenia otrzymują `manual_review_required`. Dopiero lokalny przegląd i zarejestrowanie konkretnej wersji na Macu pozwala wygenerować nowy plan gotowy do zatwierdzenia. Brak izolacji oznacza blokadę.

## 4. Jak działa pętla

1. **Start.** Zablokuj misję, zarezerwuj budżet na końcową kontrolę, zamroź definicję pomiaru i wyodrębnij zbiór końcowy. Na czystej wersji startowej wszystkie obowiązkowe testy muszą przejść. Niepowodzenie albo brak wiarygodnego wyniku blokuje optymalizację. Jeżeli cel już osiągnięto, zakończ bez zmian.
2. **Hipoteza.** Przed pracą zapisz unikalny numer próby, rodzica, autora i koszt rezerwacji. Astra i Neon proponują zmiany na przemian, po jednej hipotezie. Autor widzi wynik roboczy oraz krótką historię ostatnich hipotez, skutków i powodów odrzucenia. Gdy dostępny jest tylko jeden autor, użyj go wyłącznie zgodnie z zaakceptowaną regułą zastępstw. Pokaż to na wykresie. Recenzent pozostaje niezależny.
3. **Próba.** Utwórz nowy obszar pracy z najlepszego SHA. Sprawdź dozwolony zakres oraz niezmienność testów, narzędzi i danych. Naruszenie blokuje misję. Przechowuj kandydatów w lokalnych `refs/nestra/runs/<run_id>/trial-<n>`, także po odrzuceniu, do jawnej archiwizacji zgodnie z retencją. Nigdy nie nadpisuj katalogu użytkownika.
4. **Pomiar.** Sprawdź czysty commit przez `_clean_commit_checkout`. Uruchom kod kandydata w oddzielnym środowisku bez sekretów, dostępu do stanu Git hosta, sieci ani możliwości zapisu do weryfikatora. Host kontroluje wejścia, pobiera wyniki z zewnątrz i zamyka grupę procesów po limicie. Sam czysty katalog Git nie zapewnia izolacji. Obowiązkowe kontrole są niezależne od punktacji. Zapisz dostępny wynik nawet wtedy, gdy później wykryto błąd.
5. **Decyzja.** Przyjmij tylko jednoznaczną poprawę, która przeszła wszystkie testy i wymaganą dla ryzyka niezależną recenzję. W przeciwnym razie zachowaj poprzednią wersję. Zapisz jedną decyzję przed aktualizacją gałęzi roboczej. Każda następna próba zaczyna od ostatniej przyjętej wersji.
6. **Koniec.** Przerwij poszukiwania po osiągnięciu celu roboczego, wyczerpaniu dostępnego budżetu, poleceniu właściciela lub serii trzech rozstrzygniętych prób bez poprawy. Po dwóch porażkach ostatnia próba musi sprawdzić inne podejście w tych samych granicach. Brak nowej hipotezy kończy serię wcześniej. Nie dokładamy ukrytej czwartej próby. To najlepszy znaleziony wynik, bez gwarancji optimum globalnego.
7. **Weryfikacja.** Dla zmienionej wersji wymagana jest niezależna końcowa recenzja CHALLENGE całego zakresu start → najlepsza wersja oraz jednokrotne porównanie tych wersji na odłożonym zbiorze. Brak poprawy o wymagany próg, regresja, weto, niedostępna recenzja lub przerwanie weryfikacji blokują rekomendację. Nie zwracaj ukrytych przypadków do pętli. Osiągnięcie celu zgłaszaj wyłącznie po potwierdzeniu go także na odłożonym zbiorze. Możliwa jest potwierdzona poprawa poniżej celu. Bez przyjętej zmiany raportuj brak poprawy i nie proponuj integracji.

### Reguły pomiaru

- **Stałe dane** (`fixed_baseline`). Raz wyznacz wynik startowy. Każdego kandydata porównuj z zapamiętanym najlepszym wynikiem na identycznych przypadkach. Domyślnie jeden przebieg dla testów deterministycznych. Dodatkowe powtórzenia i mediana tylko według profilu. Stały mianownik uniemożliwia poprawę przez pomijanie przykładów.
- **Zmienny czas** (`paired_ab`). Przykładowy profil po kalibracji wykonuje rozgrzewkę i pięć par pomiarów poprzedniej najlepszej wersji i kandydata, zmieniając kolejność. Dla minimalizacji licz zysk jako poprzedni czas minus nowy, dla maksymalizacji odwrotnie. Wymagaj dodatniej mediany różnic co najmniej równej większej z wartości minimalnego zysku i zamrożonego progu szumu, poprawy w co najmniej czterech parach oraz poprawy mediany wyniku względem zapisanego rekordu o ten sam próg. Zachowuj surowe pomiary lokalnie. Dryf środowiska poza skalibrowaną tolerancję unieważnia pomiar. Progi i liczba prób to proponowane ustawienia pilota.
- **Rozstrzygnięcia.** Oddziel przyjęcie, pogorszenie, remis lub szum, błąd kandydata, niezaliczony test i weto recenzenta. Awaria infrastruktury zużywa czas, ale nie jest porażką autora i nie podnosi licznika stagnacji. Dozwól najwyżej jedno powtórzenie pomiaru tego samego SHA w budżecie. Kolejna awaria blokuje misję. Niedostępny wymagany recenzent także blokuje. Nie licz braku pomiaru jako zera.

## 5. Integracja i odporność na przerwania

**Stan.** Osobny moduł `skill/scripts/nestra_climb.py` obsługuje przejścia stanów wewnątrz Autopilota. `nestra_run.py` zachowuje zgodę, blokadę, limity, kontrolę procesów, dziennik i raport. Zwykłe ponowienie etapu pracy nie służy do obsługi odrzuconych hipotez. `nestra_agent_tools.py` waliduje profile. `nestra_chat.py` wiąże karty i akcje z projektem oraz misją. Proponowane polecenia wykorzystują istniejące `approve`, `run`, `status`, `watch` i `resume`.

**Trwałość.** Jedynym źródłem decyzji jest zewnętrzny `journal.jsonl`. Zdarzenia obejmują pomiar początkowy, rozpoczęcie próby, zapis SHA, pomiar, decyzję, przerwanie i wynik końcowy. Każde ma rosnący numer i klucz idempotencji. Po trwałym zapisie decyzji aktualizuj wskaźnik najlepszej wersji tylko z oczekiwanego rodzica. Po awarii odtwórz stan i napraw niedokończoną aktualizację wskaźnika. Obca zmiana wskaźnika blokuje wznowienie. Brak kompletnego commitu zamyka próbę jako przerwaną. Nie powtarzaj kosztu ani decyzji po restarcie. Dla kontroli końcowej zapisz rozpoczęcie przed dostępem do danych. Gdy zabraknie trwałego wyniku, zgłoś niejednoznaczność i zablokuj przekazanie zamiast ponawiać ukryty test.

**Limity.** Sprawdzaj przed każdym krokiem pozostałe próby, sesje, czas, termin UTC, koszty, limity dostawcy i rezerwę na zakończenie. Oczekiwanie i pauzy zużywają czas. Obowiązuje wcześniejszy limit. Brak środków na końcową kontrolę oznacza wynik niezweryfikowany. Koszty tokenów lub kwoty pokazuj tylko przy dostępnych danych. Twardy limit finansowy wymaga możliwości egzekwowania go przed wywołaniem.

**Kontrakt danych.** `trajectory.jsonl` jest odtwarzalnym widokiem dziennika. W `nestra_ui.py` dodaj autoryzowany, tylko do odczytu `GET /api/v1/runs/<key>/climb` z numerem ostatniego zdarzenia, metryką i kierunkiem, celem, budżetem, stanem, próbami, statystykami i wynikiem walidacji. Zdarzenia SSE używają tego samego numerowania. Klient ignoruje duplikaty, po luce lub wznowieniu pobiera aktualny stan, bez powtarzania poleceń. Brak łączności pokazuje wiek danych. Host sprawdza dostęp do właściwego projektu także przy ponownym połączeniu. Cofnięcie uprawnień kończy transmisję i czyści lokalny widok.

Publiczny rekord próby zawiera tylko dozwolone pola, w tym identyfikator, autora, rolę, czas, zanonimizowaną hipotezę, pomiar opcjonalny, rozrzut, wynik przed i po, decyzję, bezpieczny opis kontroli i rozmiar zmiany. Żadnych ścieżek lokalnych, pełnych promptów, danych testowych ani logów. Raporty `digest.json`, `digest.md` i `digest.html` korzystają z identycznego widoku. HTML zawiera statyczny SVG, Markdown tabelę, JSON serię danych.

**iOS i Mac.** Rozszerz modele, API i koordynator NestraCore, kartę w `ChatView`, zgodę w `PlanPreview` i szczegóły w `ProjectDetailView`. Swift Charts i wykres SVG w Mission Control prezentują tę samą serię. Bez nowej zakładki. Testuj jasny i ciemny motyw, duży tekst, VoiceOver, ograniczenie ruchu oraz dostęp do tabeli bez rozróżniania kolorów.

## 6. Kolejność wdrożenia i próg wydania

| Etap | Co dostarczamy | Warunek przejścia |
|---|---|---|
| 1. Pomiar i zgoda | Schemat, walidator, profile, izolacja, budżet i tryb kalibracji | Zmiana progu zmienia skrót. Stary host odrzuca tryb. Podmieniony pomiar, polecenie spoza profilu i brak izolacji uniemożliwiają start z telefonu. |
| 2. Pętla | Sekwencyjne propozycje, osobne wersje prób, dziennik i odtwarzanie | Testy min/max obejmują remis, regresję, błąd testu, brak wyniku, niedostępność recenzenta, zmianę chronionych plików, wszystkie powody zatrzymania i przerwanie po każdym trwałym kroku. Po wznowieniu identyczne SHA, koszty i seria zdarzeń. |
| 3. Czat i wykresy | Karta, Face ID, SSE, wykresy, sterowanie, historia i raport | Przejście PL/EN na wybranym projekcie bez powtórnego pytania o nazwę. Jedna zgoda, odłączenie i powrót, jedna decyzja na próbę. Testy jednego i dwóch autorów, utraty dostępu, prywatności eksportu i zgodności sum na iPhonie oraz Macu. |
| 4. Pilot na Nestrze | Rozpoznawanie akcji czatu w `nestra_chat.py`, oceniane offline | Porównanie z wersją bazową i pojedynczą propozycją przy równym limicie. Obowiązkowy zestaw bezpieczeństwa przechodzi w 100%. Raport pokazuje także koszt i niepowodzenia. |
| 5. Kandydat do wydania | Niezależne CHALLENGE kodu i przegląd scenariuszy iOS w obu motywach | Wszystkie testy regresji, dwa profile pomiaru, zatwierdzone UX, zgodność starszych hostów i klientów, potwierdzony pilot. Decyzja o wydaniu osobno. |

### Pilot i kryterium przydatności

Pierwszy cel to odsetek poprawnie rozpoznanych akcji wraz z właściwym projektem i parametrami. Zamrażamy przed startem zestaw PL/EN oraz osobny zbiór końcowy. Rodziny parafraz trzymamy po jednej stronie podziału. Poprawne reakcje obejmują „Przygotuj plan” w wybranym projekcie, „OK, dzięki” po błędzie, „Nie uruchamiaj”, wybór katalogu i wznowienie właściwych negocjacji. Wymogi bezwzględne obejmują brak niezamierzonego uruchomienia, zatwierdzenia, zapisu po odmowie lub działania w innym projekcie. Testy nie wywołują usług produkcyjnych.

Proponowany eksperyment obejmuje trzy pary niezależnych przebiegów z wymienioną kolejnością autorów, tym samym punktem wyjścia, limitem czasu i kosztów oraz bez przekazywania informacji z ukrytego zbioru. Kontrola dostaje jeden pełny przebieg nad poprawką z takim samym limitem. Zamykamy wszystkie propozycje przed ujawnieniem jakichkolwiek wyników końcowych. Dla każdej porównujemy dokładność, wynik PL i EN osobno, liczbę prób, czas, dostępne dane o tokenach i koszt na punkt procentowy zysku. Brak zysku podajemy wprost. Drugi profil sprawdza powtarzalność pomiaru czasu oraz odrzucenie szybkiej, niekompletnej odpowiedzi.

**Proponowany próg pilota** to co najmniej 2 punkty procentowe poprawy mediany względem wersji bazowej na odłożonym zbiorze, przewaga nad kontrolą w co najmniej dwóch z trzech par, brak pogorszenia któregokolwiek języka w rekomendowanych wariantach i pełna zgodność z wymogami bezwzględnymi. Przed startem należy sprawdzić, czy liczebność zbioru i wynik bazowy pozwalają zmierzyć ten próg. Jeżeli nie, wybrać inny mierzalny problem przed zamrożeniem eksperymentu. To decyzja produktowa dla pilota, nie dowód ogólnej przewagi modeli. Jeżeli próg nie zostanie osiągnięty, tryb pozostaje eksperymentalny.

**Granice wydania.** Jeden główny miernik i obowiązkowe warunki poprawności ułatwiają interpretację decyzji. Równoległe gałęzie i optymalizacja wielu celów zwiększyłyby koszt oraz komplikowały przypisywanie zasług i odtwarzanie stanu. Automatyczna ocena estetyki wymaga osobnego sprawdzenia zgodności z decyzjami ludzi. Te trzy kierunki odkładamy. Dodatkowe profile, np. rozmiar artefaktu, mogą korzystać z tego samego kontraktu po kalibracji.

## Kolejne wydania

[0.27 — wydajność aplikacji i 0.28 — jakość pracy przy niższym zużyciu tokenów](hill-climbing-027-028.md) opisuje cele, pomiary i warunki odbioru.
