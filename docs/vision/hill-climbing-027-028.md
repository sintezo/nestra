# Hill climbing w Nestrze 0.27 i 0.28

**Cele wydań, 20 grudnia 2026.** Wszystkie liczby poniżej to progi do osiągnięcia. Wyniki bazowe wymagają pomiaru na wydanych wersjach. Po każdym eksperymencie właściciel dostaje wykres ze zmianą względem bazy, kosztem prób i wynikiem niezależnej weryfikacji. Zatwierdzenie eksperymentu nie oznacza zgody na wdrożenie.

## 0.27 · Aplikacja reaguje dwa razy szybciej

Pierwszym projektem do optymalizacji będzie Nestra Mobile wraz z obsługą żądań na Macu. Profil pomiarowy ma być też dostępny dla innych projektów. Użytkownik wybiera rzeczywistą czynność, limit czasu i zachowania chronione przed regresją.

> Przyspiesz otwieranie długiego czatu. Zachowaj historię, pozycję przewijania i dostępność. Pokaż, na co idzie czas.

| Cel względem stabilnej 0.26 | Warunek odbioru |
| --- | --- |
| **O 50% krótszy czas reakcji p95** | Każdy z trzech scenariuszy spełnia próg oddzielnie. P95 to czas, w którym kończy się 95 na 100 operacji. |
| **O 60% mniej przycięć** | Czas przekroczeń budżetu klatki na minutę przewijania czatu i wykresu. |
| **O 30% mniej pamięci** | Szczytowe zużycie pamięci aplikacji po 20 cyklach otwierania i zamykania dużej misji. |
| **Zero utraty funkcji** | Wszystkie istniejące ścieżki użytkownika przechodzą w jasnym i ciemnym motywie. Bez znikających danych, podwójnych akcji, obejścia Face ID ani utraty obsługi VoiceOver. |

Trzy osobne misje minimalizują p95. Każda ma także bezwzględny próg na referencyjnym urządzeniu w sieci lokalnej.

1. Zimny start do aktywnego pola wpisywania w ostatnim projekcie w **1,2 s**.
2. Przełączenie na czat z 10 000 wiadomości do przewijalnej, poprawnej ostatniej strony w **250 ms**.
3. Otwarcie misji ze 100 próbami do poprawnego wykresu z działającym wyborem próby w **350 ms**.

**Jak mierzyć.** Zamrozić zestaw danych, urządzenia, wersje systemu, kompilację Release, profil sieci i reguły rozgrzewki. Mierzyć na fizycznym iPhonie oraz Macu. Oznaczyć osobno czas sieci, hosta, dekodowania i renderowania. Sprawdzić również wolniejszy model telefonu i profil LTE. Wczytanie pustego ekranu lub samego szkieletu nie kończy pomiaru. Przekroczenia limitu czasu i błędne wyniki pozostają w raporcie.

**Reguła wyboru.** Optymalizować jedno wąskie gardło naraz. W przeplatanych seriach A/B i B/A przyjmować zmianę tylko powyżej progu szumu, z pełnymi testami i bez pogorszenia pozostałych czasów, zużycia energii lub pamięci o ponad 5%. Odbiór wymaga osobnego zestawu danych, co najmniej 100 pomiarów na wariant i scenariusz, oraz 95-procentowego przedziału ufności dla poprawy wykluczającego zero. Testy symulatora sprawdzają zachowanie interfejsu. Wynik wydajności wymaga urządzenia.

**Widok właściciela.** Wykres p50 i p95 dla każdego scenariusza z linią celu, podział opóźnienia na etapy oraz osobne wykresy pamięci i przycięć. Dotknięcie punktu pokazuje hipotezę autora, wynik, rozrzut i przyczynę decyzji. Odróżnić brak pomiaru od regresji.

## 0.28 · Więcej poprawnych rezultatów za połowę tokenów

Punktem odniesienia będzie stabilna 0.27 z tymi samymi modelami i narzędziami, na identycznych zadaniach i z tymi samymi uprawnieniami.

> Zmniejsz zużycie tokenów przy naprawach błędów. Zachowaj niezależne review i podnieś odsetek zadań zaliczonych za pierwszym razem.

| Cel względem stabilnej 0.27 | Warunek odbioru |
| --- | --- |
| **O 50% mniej tokenów na zaakceptowane zadanie** | Suma tokenów wszystkich wywołań w całej serii podzielona przez liczbę niezależnie zaliczonych zadań. |
| **O połowę mniej niezaliczonych zadań i minimum 95% zaliczonych** | Oba warunki obowiązują równocześnie. Przy bazie 92% celem jest minimum 96%. |
| **Co najmniej 90% sukcesów za pierwszym podejściem** | Pełne testy i recenzja przechodzą bez zwrotu do autora lub interwencji właściciela po zatwierdzeniu zakresu. |
| **O 40% niższy koszt pieniężny na sukces** | Tam, gdzie znane są ceny i kompletne dane rozliczeniowe. Bez tych danych wynik kosztowy ma status niezweryfikowany. |
| **Zero krytycznych regresji** | Pełne testy uprawnień, integralności danych, negacji i zgód. Żadna kategoria zadań ani język nie mogą stracić więcej niż 2 p.p. skuteczności. P95 czasu ukończenia nie może wzrosnąć o ponad 5%. |

**Co może zmieniać pętla.** Dobór kontekstu ze źródeł, ponowne użycie wyników związanych z tym samym stanem repozytorium, zwięzłość przekazania zadania, kolejność i podział pracy agentów. Każda zmiana polityki ma wersję i możliwość powrotu do poprzedniego wariantu. Testy, wymagane review, zbiór końcowy, uprawnienia i zgody pozostają poza zakresem zmian.

**Co liczymy.** Każde zlecone zadanie jest w mianowniku skuteczności. Zliczać wejście i wyjście wszystkich agentów, planowanie, koordynację, wykonanie, recenzje, ponowienia i porażki. Tokeny buforowane i tokeny rozumowania wykazywać oddzielnie, bez podwójnego doliczania składników sum dostawcy. Raportować też koszt poszukiwania nowej polityki oraz liczbę przyszłych zadań potrzebną do jego zwrotu. Przy zerze sukcesów, niepełnej telemetrii lub awarii dostawcy nie ogłaszać oszczędności.

**Eksperyment.** Zamrozić przed startem co najmniej 300 niezależnych zadań końcowych w PL i EN, z równą reprezentacją napraw, nowych funkcji, refaktoryzacji, testów i planowania. Do poszukiwań używać osobnego materiału. Na zbiorze końcowym raz porównać w losowej kolejności sparowane wykonania bazy i kandydata. Oceniać działanie przez testy i niezależną ocenę bez ujawniania autora ani kosztu. Raportować 95-procentowe przedziały ufności wyznaczone przez ponowne losowanie par. Wymagać potwierdzonej poprawy kosztu tokenowego i jakości. Brak rozstrzygnięcia pozostaje widoczny.

**Widok właściciela.** Wykres kosztu względem jakości z zaznaczoną bazą, celem i wariantami odrzuconymi. Obok koszt zaakceptowanego zadania, skuteczność pierwszej próby, pokrycie telemetrią i koszt według roli. Filtry według projektu, kategorii i języka. Pokazać osobno wkład autora i recenzenta oraz udział awarii. Nie tworzyć rankingu agentów wykonujących różne zadania.

## Kolejność

1. **0.26** daje wersjonowane pomiary, kontrolowane próby, niezależną ocenę i historię kosztów. Dwie krótkie misje sprawdzają współpracę. Nie rozstrzygają przewagi strategii.
2. **0.27** dostarcza profil pomiarowy aplikacji i testuje go na samej Nestrze. Najpierw mierzymy bazę, potem wybieramy największe źródło opóźnienia.
3. **0.28** używa wyników rzeczywistych zadań do wyboru tańszej i skuteczniejszej współpracy. Dopiero po spełnieniu obu progów można proponować nową politykę jako domyślną.

Każde uruchomienie na płatnych modelach podlega osobnemu zatwierdzonemu budżetowi. Niniejsze cele nie uruchamiają żadnych misji.
