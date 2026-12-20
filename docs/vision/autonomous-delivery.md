# Nestra od celu do potwierdzonego wyniku

Projekt do wersji 0.29–0.31 na bazie [v0.28.0](https://github.com/sintezo/nestra/releases/tag/v0.28.0). To propozycja działania, bez uruchamiania misji lub zmiany uprawnień.

**Właściciel zleca wynik, określa granice i odkłada telefon.** Mac prowadzi jedną misję, dopóki nie potwierdzi wyniku u odbiorcy albo nie wyczerpie dozwolonych sposobów działania. Nawet przy równoległej pracy pojawia się jedna karta i jeden rachunek. Liczba wywołań agentów nie jest miarą postępu.

## Jak zaczyna się i kończy jedna noc pracy

> Do rana przyspiesz otwieranie czatu z 10 000 wiadomości na iPhonie. W 95% przypadków ma być gotowy w 250 ms. Zachowaj całą historię i pozycję przewijania. Jeżeli sprawdzisz wynik na telefonie, dostarcz wersję grupie wewnętrznej.

1. Z telefonu, Maca lub powiązanego wątku T3 powstaje jeden szkic. Mac rozpoznaje projekt, odczytuje stan repozytorium i sprawdza dostępność urządzenia, danych testowych, recenzenta oraz kanału dostawy. Pokazuje, co może zrobić dziś. Brak fizycznego telefonu widać przed kosztownym startem. Właściciel może wybrać przygotowanie pomiaru jako mniejszy cel. System sam nie obniża kryterium do czasu serwera.
2. Jedna karta pokazuje próg, chronione zachowania, zakres zmian, koszt maksymalny, dokładny termin ze strefą czasową i skutki zewnętrzne. Przykładowy wariant wydania wskazuje repozytorium, wersję, numer buildu, dozwolone scalenie, tag, publiczny GitHub Release i konkretną grupę wewnętrzną. Samo „wyślij na TestFlight” nie upoważnia do publicznego wydania. Jeśli aktualna ścieżka wymaga publicznego tagu, karta ujawnia to przed startem i proponuje odrębny wariant dystrybucji wewnętrznej.
3. Po zgodzie Face ID lub lokalnym zatwierdzeniu można zamknąć T3 i aplikację. Mac sam diagnozuje, wdraża, porównuje i poprawia. Gdy szybszy wariant gubi wiadomości, jest odrzucany. Gdy zaakceptowany wariant spełnia cel, dalsze próby tracą uzasadnienie.
4. Rano karta wskazuje dokładny efekt. Dla tej misji potrzebne są pomiar na telefonie, działające przewijanie, niezależna weryfikacja oraz potwierdzony dostęp grupy do buildu. „Wysłano do Apple” to wciąż stan pośredni. Jeśli brakuje dowodu, właściciel widzi, co udało się zachować i jaki pojedynczy krok odblokuje dalszą pracę.

## Jedna zgoda obejmuje tylko wybrane działania

| Wybrany koniec misji | Dodatkowe uprawnienia | Co kończy pracę |
|---|---|---|
| Zweryfikowana gałąź, domyślnie | Zmiany w izolacji w dozwolonym zakresie | Wskazany commit, testy, dowody odbioru i możliwość odtworzenia |
| PR z zielonym CI | Push do wskazanego repozytorium i otwarcie PR | Link, wymagane kontrole dla bieżącej rewizji, rozstrzygnięte istotne uwagi |
| Dostawa | Osobno zaznaczone scalenie, tag i publikacja, upload oraz przypisanie do grupy, stosownie do wybranej ścieżki | Potwierdzenie każdego wymaganego skutku u odbiorcy |

Wszystkie wybrane działania można objąć jednym świadomym zatwierdzeniem. Wcześniejsza zgoda na inną wersję nie przechodzi automatycznie. Osobne ustawienie projektu może wymagać końcowego Face ID. Nowy kanał, zmienione kryterium, naruszenie zakresu lub zwiększenie budżetu oznaczają pauzę przed przekroczeniem granicy. Odmowa lub brak odpowiedzi niczego nie rozszerzają. Aktualizacja działającego hosta wymaga odrębnego wskazania nawet wtedy, gdy zgoda obejmuje GitHub i TestFlight.

## Pięć etapów pod jednym identyfikatorem

**1. Ustal cel.** Rozmowa, ręcznie wybrana idea i powiązane zlecenie z T3 trafiają do jednego rekordu. Umowa w proponowanym formacie 0.8 wskazuje `pipeline_id`, projekt, Maca, właściciela, bazową rewizję, kryteria obowiązkowe i pożądane, profile pomiarów, dozwolone narzędzia, budżety, granice napraw i warunki dostawy. Odczyt repozytorium i rozpoznanie lokalne poprzedzają płatne wywołania. Negocjacje wymagające modeli także muszą mieć pokrycie w budżecie. Pomysł, obserwacja i historia interwencji mogą być źródłem propozycji. Same nie zlecają pracy.

**2. Zbuduj.** Mac rozbija cel na sprawdzalne kroki istniejącego Autopilota 0.6. Proste zadanie wykonuje jeden agent. Dla otwartego problemu stosuje NEGOTIATE, dla rozłącznych części SPLIT w izolacji, dla ryzykownych zmian niezależny CHALLENGE. Wyłącznie host przydziela pracę. Każdy wykonawca dostaje jedno zlecenie i minimum danych. Usterka wraca z oczekiwanym zachowaniem, obserwacją i sposobem odtworzenia. Weto bez wyjaśnienia nadal blokuje akceptację. Plan napraw można zmieniać tylko w zatwierdzonym zakresie. Powtarzanie tej samej nieskutecznej próby bez nowych przesłanek kończy się zatrzymaniem.

**3. Optymalizuj, kiedy warto.** Jeśli produkt już spełnia wszystkie wymagania, pomiń poszukiwanie. Jeśli brakuje mierzalnego wyniku, użyj zatwierdzonego profilu 0.7 na sprawdzonym commicie po budowie. Dla czystej optymalizacji zacznij bezpośrednio od bazy. Najpierw zmierz punkt wyjścia, potem zmieniaj jedno wąskie gardło naraz. Zachowaj tylko wynik ponad szumem bez regresji. Porównaj finalny produkt również z pierwotną bazą, żeby poprawa po budowie nie ukryła straty względem startu. Po zmianach integracyjnych ponownie sprawdź cały zakres techniczny i użytkowy. Wymagania jakości mogą tylko rosnąć wraz z ryzykiem faktycznego diffu.

**4. Dostarcz.** Po teście działania i niezależnym przeglądzie zamroź kandydata. Sprawdź raz na oddzielnym zbiorze końcowym. Dla interfejsu dołącz ścieżkę jasną i ciemną. Dla wymaganego wyniku fizycznego obowiązują kryteria urządzenia. Jeśli poprawa nie osiąga obowiązkowego celu, przedstaw ją jako częściowy wynik. Po nieudanej ocenie końcowej nie trenuj na jej wyniku. Następna seria wymaga nowego zestawu i zgody. Wykonaj tylko dozwolone działania z tabeli. Zmiana kodu po ocenie unieważnia zależne dowody. Zmianę identyfikatora po scaleniu potwierdź zgodnością drzewa źródeł i parametrów kompilacji, a skutki przypisz do rzeczywistej rewizji.

**5. Rozlicz i ucz się.** Zapisz w raporcie cel, wyniki, próbę odbioru, koszt całości, interwencje oraz dowody zewnętrzne. Zrealizowaną ideę można automatycznie zarchiwizować tylko przy jawnym powiązaniu i zgodzie na takie porządkowanie. Nowe wnioski trafiają do propozycji. W kolejnej misji można wykorzystać sprawdzoną politykę pracy. Bieżących kryteriów, testów i wymagań recenzji nie wolno optymalizować kosztem jakości.

## Co łączy dziś wersja 0.28.0

| Element | Stan w kodzie | Brakujące połączenie |
|---|---|---|
| Pomysł i plan | [Idea Hive](../../skill/scripts/nestra_ideas.py) przechowuje pomysły i odnośniki do szkiców. [Kompilator roadmapy](../../skill/scripts/nestra_roadmap.py) tworzy plan. | Powiązanie pomysłu z potwierdzonym wynikiem produktu i zamknięciem pracy. |
| Zgoda i wykonanie | [Autopilot](../../skill/scripts/nestra_run.py) wiąże plan z repozytorium i izoluje zmiany. W `execute_run` plan optymalizacji oddaje sterowanie do osobnego wykonawcy. | Przekazanie sprawdzonej wersji pomiędzy budową i optymalizacją bez drugiej ręcznej misji. |
| Jakość | [Profile](../../skill/scripts/nestra_profiles.py) rozróżniają poprawność techniczną i wynik dla użytkownika. [Optymalizacja](../../skill/scripts/nestra_climb.py) porównuje kandydatów i używa osobnego zbioru końcowego. | Ocena całego wyniku po integracji. Dziś optymalizacja może zakończyć się statusem `COMPLETED` bez poprawy albo z poprawą poniżej celu. |
| Czas i koszt | [Wspólny zegar](../../skill/scripts/nestra_common.py) obserwuje postęp. [Wydajność](../../skill/scripts/nestra_app_perf.py) rozróżnia pomiar Maca i telefonu. [Efektywność](../../skill/scripts/nestra_efficiency.py) rozlicza dostarczone wywołania. | Jeden rachunek od analizy po publikację, w tym koszt odrzuconych propozycji i napraw. |
| Widoczność | [Mission Control](../../skill/scripts/nestra_ui.py) odkrywa katalogi przebiegów, serwuje zdarzenia i raporty. | Zwykła sesja T3 bez przebiegu Nestry nie pojawia się sama. Potrzebne jest jawne połączenie z pracą zewnętrzną. |
| Wydanie | [GitHub](../../.github/workflows/release.yml) tworzy wydanie po wypchnięciu stabilnego tagu. [TestFlight](../TESTFLIGHT_RELEASE.md) wymaga osobnego polecenia. | Wspólne zezwolenie i potwierdzenia dla każdego kanału. W aktualnym planie `allow_production_actions=true` jest odrzucane. |

## Co musi pamiętać Mac

- **Jeden stan.** Rozszerzamy istniejący mechanizm blokad, zewnętrznego dziennika i raportów. Nadrzędny rekord przechowuje identyfikatory przebiegów, wejściowy i wyjściowy commit każdego etapu, dowody, rezerwacje i kolejną dozwoloną operację. Na początek wystarczy sekwencja etapów. Oddzielny graf rozproszonych zadań nie jest potrzebny.
- **Przekazanie pracy.** Zatwierdzony wzorzec przejścia pozwala hostowi wyprowadzić następny plan z dokładnego wyniku poprzednika. Host zapisuje to powiązanie, sprawdza właściciela, rewizję uprawnień, projekt i budżet. Nie kopiuje zgody na dowolny nowy plan. Odpowiedzialność za publikację pozostaje w wydzielonej usłudze hosta. Proces zmieniający kod nie dostaje kluczy wydawniczych ani prawa uruchamiania własnego skryptu publikacji.
- **Odzyskiwanie.** Przed skutkiem zewnętrznym zapisz zamiar i jednoznaczny klucz operacji. Po wykonaniu zapisz dowód. Po restarcie Mac odtwarza stan, uzgadnia Git, PR, tag, numer buildu i grupę, dopiero potem wybiera kolejny krok. Niejasnego wyniku nie powtarza w ciemno. Operacje anulowane lub cofnięte zatrzymują kolejne zapisy. Wcześniejsza publikacja pozostaje jawna. Wymaga osobnego, dozwolonego działania naprawczego.
- **Czas i koszt.** Każdy wykonawca ma własny kroczący zegar ciszy. Zmienia go wyłącznie wiarygodny sygnał pracy tego wykonawcy. Czekanie na CI, Apple lub właściciela nie uruchamia kolejnego modelu. Po powiadomieniu albo kontrolnym odczycie host sprawdza stan. Termin i zatwierdzone limity pozostają wiążące także po restarcie. Przed każdą próbą zarezerwuj budżet na nią oraz końcową kontrolę. Jeśli dostawca nie pozwala egzekwować twardego limitu kosztu, nie obiecuj takiej granicy i nie rozpoczynaj pracy wymagającej tej gwarancji.
- **Prywatność i T3.** Po świadomym powiązaniu projektu adapter korzysta z dostępnych, udokumentowanych zdarzeń lub jawnego eksportu. Najpierw potwierdź dostępność na rzeczywistym wątku. Bez takiego źródła oznacz ograniczoną widoczność. Nie skanuj prywatnych katalogów T3. Zewnętrzny wątek jest tylko do odczytu. Nie naliczaj drugi raz kosztów tej samej pracy zgłoszonej przez T3 i hosta. Utrata transmisji oznacza nieznany stan. Nie jest podstawą do anulowania agenta.

### Co robić po awarii

| Zdarzenie | Automatyczna odpowiedź | Kiedy pytać |
|---|---|---|
| Zerwana transmisja telefonu | Odtwórz stan z Maca, pobierz brakujące zdarzenia, odrzuć duplikaty | Tylko gdy trzeba odzyskać dostęp |
| Błąd dostawcy | Odróżnij ciszę, odmowę narzędzia, limit i weto. Dopuść innego zatwierdzonego autora w ramach budżetu | Brak niezależnego recenzenta lub konieczność nowej zgody |
| CI odrzuca poprawkę | Reprodukcja, test regresji, naprawa w granicach zgody, ponowienie dotkniętych kontroli | Zużyty zbiór końcowy, brak postępu lub wyjście poza zakres |
| GitHub opublikowany, Apple jeszcze nie widzi buildu | Pokaż częściową dostawę. Sprawdź dokładny numer i grupę. Nie wypychaj ponownie tagu ani IPA | Nierozstrzygnięty skutek po terminie lub potrzebna zmiana numeru |
| Cofnięcie uprawnień | Zatrzymaj dalsze mutacje, usuń widok chronionych danych i nie przywracaj samoczynnie zgody | Wyłącznie uprawniony właściciel może zatwierdzić dalszą pracę |

## Co widzisz na telefonie

Jedna karta w czacie i szczegółach misji pokazuje wynik względem celu, ukończone kryteria, ostatni potwierdzony krok i następną akcję. Obok widać aktywnego agenta, czas od ostatniego postępu, pozostały budżet i świeżość danych. Po rozwinięciu są trzy widoki.

1. **Wynik produktu** — baza, próby, najlepszy wariant, próg, brakujące pomiary i wynik końcowy. Dla czasu reakcji także p50, p95, urządzenie oraz udział hosta, sieci i renderowania.
2. **Praca agentów** — wkład autora, recenzje, weta z powodem, przerwy dostawcy, tokeny i pokrycie pomiarem. Odmienne role nie tworzą rankingu. Prywatne rozumowanie pozostaje poza interfejsem.
3. **Dostawa** — odnośniki do zmian, CI i wydań, potwierdzenia grupy, nierozwiązane decyzje oraz historia zgód.

Pauza i zatrzymanie są dostępne dla zleceń kontrolowanych przez Nestrę. Powiadomienia bez szczegółów tylko przy wymaganej interwencji lub końcu pracy. Jedna decyzja ma pokazać skutek, możliwe opcje i rekomendację. Przejściowa awaria z dozwoloną drogą odzyskania nie budzi właściciela.

## Kolejność wdrożenia i próby odbioru

**0.29 · Jedna widoczna misja.** Kontrakt, rejestr kosztów wszystkich ról od pierwszego wywołania, trwałe wznowienie, weto z dowodem, karta iPhone’a i odczyt T3. Pierwszy test na Nestrze prowadzi od czatu do lokalnego, zweryfikowanego wyniku dla profilu `app_chat` na Macu. Sprawdź na połączonych urządzeniach p95 poniżej 2 s od dostępnego zdarzenia T3 do karty. Pokaż oddzielnie przerwę w źródle. W zatwierdzonym wcześniej eksperymencie niezawodności wymagaj co najmniej 80% kompletnych par przebiegów z Astrą i Neonem. Licz wszystkie zaplanowane pary i pokazuj liczebność. Uzasadnione weto jest rozstrzygnięciem, awaria dostawcy nim nie jest. To próg niezawodności, nie dowód wyższej jakości.

**0.30 · Od budowy do dostawy.** Przekazanie wyniku z wykonawcy 0.6 do opcjonalnej optymalizacji 0.7, ponowna ocena po integracji, konektory wydawnicze i odzyskiwanie. Uruchom trzy pełne testy z restartem i kontrolowanymi usługami zewnętrznymi. Pierwszy ma dostarczyć sprawdzony PR po nocy, drugi odrzucić szybki wariant z utratą wiadomości i zatrzymać się bez publikacji, trzeci odtworzyć dostawę po przerwaniu między uploadem a potwierdzeniem Apple. Później potwierdź rzeczywistą dostawę w ograniczonym, jawnie zatwierdzonym pilocie. Test symulowany nie zastępuje dostępu testera.

**0.31 · Praca ciągła w określonych granicach.** Dołącz fizyczny iPhone i automatyczny eksport obserwacji Release. Uruchamiaj następną pozycję z zatwierdzonej kolejki tylko w ramach zakresu, priorytetów, zależności, wspólnego budżetu i terminu. Zablokowane zadanie nie wstrzymuje niezależnego. Wygasła zgoda, brak zadań lub wyczerpanie budżetu kończą cykl. Swobodne obserwacje nie dopisują same nowych misji.

**Dwie pętle na różnych danych.** Wewnątrz misji poprawiamy produkt. Pomiędzy misjami porównujemy konkurencyjne polityki współpracy i koszt wszystkich prób, także nieudanych. Dopiero po teście niezawodności, pełnej telemetrii i niezależnym, jednorazowym porównaniu na co najmniej 300 dopasowanych zadaniach PL/EN z naprzemienną kolejnością i ślepą oceną można zaproponować zmianę domyślnej polityki. Obowiązują [pełne kryteria 0.27 i 0.28](hill-climbing-027-028.md), w tym co najmniej 100 par na scenariusz fizyczny, o połowę mniej tokenów na zaakceptowane zadanie i minimum 95% zaliczonych zadań. Niepełne rachunki nie potwierdzają oszczędności finansowych. Zmiana wymaga zgody, wersjonowania i drogi powrotnej.

**Jak oceniać autonomię.** Licz udział wszystkich zatwierdzonych misji z dowodem osiągnięcia wybranego celu bez kolejnej decyzji człowieka. Osobno raportuj zablokowane, anulowane, poprawnie zatrzymane oraz liczbę koniecznych i zbędnych interwencji. W próbach odbioru wymagaj zera fałszywych sukcesów, nieuprawnionych działań, powtórzonych skutków, ponownych ocen jednorazowego zbioru i ujawnień danych. Oceniaj też czas oraz koszt na potwierdzony wynik. Żadna poprawa średniej nie rekompensuje błędnej publikacji.

## Zakres weryfikacji projektu

Astra i Neon zatwierdziły projekt w trybie NEGOTIATE. Na kodzie v0.28.0 przeszło 85 testów istniejących mechanizmów, w tym wznawiania, pomiarów, rozliczeń oraz obsługi wydań w środowisku testowym. Osobno sprawdzono 18 wariantów modelu decyzji dla przykładu z długim czatem. Pozostaje wdrożyć połączenia i sprawdzić pełny przebieg na rzeczywistych urządzeniach i usługach.
