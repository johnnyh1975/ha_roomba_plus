"""Our own error texts, translated: the battery and charging errors
(4.5.0) and the description and action where the app points to a guide
(4.8, `GUIDE_ERROR_CATALOGUE` in const.py).

101-121 ARE OURS WHOLE. Every other error text comes from iRobot's app
for the robot's generation (roombapy-prime: `vendor_errors_classic` for
Classic, `vendor_errors` for Prime; see `get_localized_error_entry`).
These seventeen stay ours because the Classic app shows nothing specific
for them -- "Charging error", "@val has a battery error.", or "Follow our
step-by-step guide" -- while iRobot's own help page for each code says
what is wrong (Classic 980 pages "Charging Error 1-9, 19, 21", Prime
pages 10601-10622; see `OWN_ERROR_SOURCES` in const.py). The texts are
written for this project from those pages, not copied.

English is in `ERROR_CATALOGUE` (const.py). A language or field missing
here falls back to English, never to an empty string.
"""

from typing import Final

# code -> language -> (label, description, action)
_TEXTS: Final[dict[int, dict[str, tuple[str, str, str]]]] = {
    101: {
        "de": ("Batterie nicht verbunden", "Die Batterie wird nicht erkannt.", "Prüfen, ob die Batterie fest sitzt. Bei Bedarf Support kontaktieren."),
        "es": ("Batería no conectada", "No se detecta la batería.", "Compruebe que la batería esté bien asentada. Contacte con soporte si es necesario."),
        "fr": ("Batterie non connectée", "La batterie n'est pas détectée.", "Vérifiez que la batterie est bien en place. Contactez le support si nécessaire."),
        "it": ("Batteria non collegata", "La batteria non viene rilevata.", "Verificare che la batteria sia ben inserita. Contattare l'assistenza se necessario."),
        "nl": ("Batterij niet aangesloten", "De batterij wordt niet gedetecteerd.", "Controleer of de batterij goed is geplaatst. Neem indien nodig contact op met de support."),
        "pl": ("Akumulator niepodłączony", "Akumulator nie został wykryty.", "Sprawdź, czy akumulator jest dobrze osadzony. W razie potrzeby skontaktuj się z pomocą techniczną."),
        "pt": ("Bateria não ligada", "A bateria não é detetada.", "Verifique se a bateria está bem encaixada. Contacte o suporte se necessário."),
    },
    102: {
        "de": ("Batterie lädt nicht", "Ein Fehler wurde erkannt, die Batterie wird nicht geladen.", "Batterie herausnehmen und wieder einsetzen. War der Roboter in der Nähe von Flüssigkeit, auf Wasserschaden prüfen. Bleibt der Fehler, iRobot-Support kontaktieren."),
        "es": ("La batería no se carga", "Se ha detectado un fallo y la batería no se carga.", "Retire la batería y vuelva a colocarla. Si el robot ha estado cerca de líquidos, compruebe si hay daños por agua. Si el error persiste, contacte con el soporte de iRobot."),
        "fr": ("La batterie ne charge pas", "Une erreur a été détectée et la batterie ne charge pas.", "Retirez la batterie et remettez-la en place. Si le robot a été en contact avec un liquide, vérifiez l'absence de dégâts des eaux. Si l'erreur persiste, contactez le support iRobot."),
        "it": ("La batteria non si ricarica", "È stato rilevato un errore e la batteria non si ricarica.", "Rimuovere la batteria e reinserirla. Se il robot è stato vicino a liquidi, verificare la presenza di danni da acqua. Se l'errore persiste, contattare l'assistenza iRobot."),
        "nl": ("Batterij laadt niet op", "Er is een fout gedetecteerd en de batterij laadt niet op.", "Haal de batterij eruit en plaats hem terug. Is de robot in de buurt van vloeistof geweest, controleer dan op waterschade. Blijft de fout bestaan, neem contact op met iRobot-support."),
        "pl": ("Akumulator się nie ładuje", "Wykryto błąd i akumulator się nie ładuje.", "Wyjmij akumulator i włóż go ponownie. Jeśli robot miał kontakt z cieczą, sprawdź, czy nie został zalany. Jeśli błąd nie ustępuje, skontaktuj się z pomocą techniczną iRobot."),
        "pt": ("A bateria não carrega", "Foi detetado um erro e a bateria não está a carregar.", "Retire a bateria e volte a colocá-la. Se o robô esteve perto de líquidos, verifique se há danos causados pela água. Se o erro persistir, contacte o suporte iRobot."),
    },
    103: {
        "de": ("Ladesystem defekt", "Das Ladesystem des Roboters funktioniert nicht richtig.", "iRobot-Support kontaktieren."),
        "es": ("Fallo del sistema de carga", "El sistema de carga del robot no funciona correctamente.", "Contacte con el soporte de iRobot."),
        "fr": ("Défaut du système de charge", "Le système de charge du robot ne fonctionne pas correctement.", "Contactez le support iRobot."),
        "it": ("Guasto del sistema di ricarica", "Il sistema di ricarica del robot non funziona correttamente.", "Contattare l'assistenza iRobot."),
        "nl": ("Storing in het laadsysteem", "Het laadsysteem van de robot werkt niet goed.", "Neem contact op met iRobot-support."),
        "pl": ("Usterka układu ładowania", "Układ ładowania robota nie działa prawidłowo.", "Skontaktuj się z pomocą techniczną iRobot."),
        "pt": ("Falha no sistema de carregamento", "O sistema de carregamento do robô não está a funcionar corretamente.", "Contacte o suporte iRobot."),
    },
    104: {
        "de": ("Kein Ladestrom", "Es wird kein Ladestrom empfangen.", "Netzkabel und Steckdose der Ladestation prüfen. Ladekontakte reinigen."),
        "es": ("Sin corriente de carga", "No se recibe corriente de carga.", "Compruebe el cable de alimentación y la toma de la base. Limpie los contactos de carga."),
        "fr": ("Aucun courant de charge", "Aucun courant de charge n'est reçu.", "Vérifiez le câble d'alimentation et la prise de la base. Nettoyez les contacts de charge."),
        "it": ("Nessuna corrente di ricarica", "Non viene ricevuta alcuna corrente di ricarica.", "Controllare il cavo di alimentazione e la presa della base. Pulire i contatti di ricarica."),
        "nl": ("Geen laadstroom", "Er wordt geen laadstroom ontvangen.", "Controleer de voedingskabel en het stopcontact van het basisstation. Reinig de laadcontacten."),
        "pl": ("Brak prądu ładowania", "Robot nie otrzymuje prądu ładowania.", "Sprawdź kabel zasilający i gniazdko stacji. Wyczyść styki ładowania."),
        "pt": ("Sem corrente de carregamento", "Não está a ser recebida corrente de carregamento.", "Verifique o cabo de alimentação e a tomada da base. Limpe os contactos de carregamento."),
    },
    105: {
        "de": ("Ladestrom zu niedrig", "Der Ladestrom liegt unter dem erwarteten Niveau.", "Ladekontakte am Roboter und an der Ladestation reinigen."),
        "es": ("Corriente de carga demasiado baja", "La corriente de carga está por debajo del nivel esperado.", "Limpie los contactos de carga en el robot y la base."),
        "fr": ("Courant de charge trop faible", "Le courant de charge est inférieur au niveau attendu.", "Nettoyez les contacts de charge sur le robot et la base."),
        "it": ("Corrente di ricarica troppo bassa", "La corrente di ricarica è inferiore al livello previsto.", "Pulire i contatti di ricarica sul robot e sulla base."),
        "nl": ("Laadstroom te laag", "De laadstroom ligt onder het verwachte niveau.", "Reinig de laadcontacten op de robot en het basisstation."),
        "pl": ("Zbyt niski prąd ładowania", "Prąd ładowania jest niższy niż oczekiwany.", "Wyczyść styki ładowania na robocie i na stacji."),
        "pt": ("Corrente de carregamento demasiado baixa", "A corrente de carregamento está abaixo do nível esperado.", "Limpe os contactos de carregamento no robô e na base."),
    },
    106: {
        "de": ("Batterie zu warm", "Die Batterietemperatur ist zu hoch zum Laden.", "Roboter an einen kühleren Ort bringen und vor dem Laden warten."),
        "es": ("Batería demasiado caliente", "La temperatura de la batería es demasiado alta para cargar.", "Mueva el robot a un lugar más fresco y espere antes de cargar."),
        "fr": ("Batterie trop chaude", "La température de la batterie est trop élevée pour charger.", "Déplacez le robot vers un endroit plus frais et attendez avant de charger."),
        "it": ("Batteria troppo calda", "La temperatura della batteria è troppo alta per la ricarica.", "Spostare il robot in un luogo più fresco e attendere prima di ricaricare."),
        "nl": ("Batterij te warm", "De batterijtemperatuur is te hoog om op te laden.", "Verplaats de robot naar een koelere plek en wacht voordat u oplaadt."),
        "pl": ("Akumulator zbyt ciepły", "Temperatura akumulatora jest zbyt wysoka, aby go ładować.", "Przenieś robota w chłodniejsze miejsce i odczekaj przed ładowaniem."),
        "pt": ("Bateria demasiado quente", "A temperatura da bateria está demasiado alta para carregar.", "Mova o robô para um local mais fresco e aguarde antes de carregar."),
    },
    107: {
        "de": ("Batterie zu kalt", "Die Batterie ist zu kalt zum Laden.", "Roboter und Station in einen Raum mit normaler Zimmertemperatur (etwa 15–23 °C) bringen und dort laden."),
        "es": ("Batería demasiado fría", "La batería está demasiado fría para cargar.", "Lleve el robot y la base a una habitación a temperatura ambiente normal (unos 15–23 °C) y cárguelo allí."),
        "fr": ("Batterie trop froide", "La batterie est trop froide pour être chargée.", "Placez le robot et sa base dans une pièce à température ambiante normale (environ 15–23 °C) et chargez-le là."),
        "it": ("Batteria troppo fredda", "La batteria è troppo fredda per la ricarica.", "Portare il robot e la base in una stanza a temperatura ambiente normale (circa 15–23 °C) e ricaricarlo lì."),
        "nl": ("Batterij te koud", "De batterij is te koud om op te laden.", "Zet de robot en het basisstation in een ruimte op normale kamertemperatuur (ongeveer 15–23 °C) en laad hem daar op."),
        "pl": ("Akumulator zbyt zimny", "Akumulator jest zbyt zimny, aby go ładować.", "Przenieś robota i stację do pomieszczenia o normalnej temperaturze pokojowej (ok. 15–23 °C) i tam go naładuj."),
        "pt": ("Bateria demasiado fria", "A bateria está demasiado fria para carregar.", "Leve o robô e a base para uma divisão à temperatura ambiente normal (cerca de 15–23 °C) e carregue-o aí."),
    },
    108: {
        "de": ("Batterie lädt nicht", "Die Batterie lädt nicht, meist wegen ihrer Temperatur oder weil sie keine Original-Batterie von iRobot ist.", "Den Roboter bei Zimmertemperatur laden und eine Original-Batterie von iRobot verwenden."),
        "es": ("La batería no se carga", "La batería no se carga, normalmente por su temperatura o porque no es una batería original de iRobot.", "Cargue el robot a temperatura ambiente y utilice una batería original de iRobot."),
        "fr": ("La batterie ne charge pas", "La batterie ne charge pas, généralement à cause de sa température ou parce qu'il ne s'agit pas d'une batterie d'origine iRobot.", "Chargez le robot à température ambiante et utilisez une batterie d'origine iRobot."),
        "it": ("La batteria non si ricarica", "La batteria non si ricarica, di solito per la sua temperatura o perché non è una batteria originale iRobot.", "Ricaricare il robot a temperatura ambiente e utilizzare una batteria originale iRobot."),
        "nl": ("Batterij laadt niet op", "De batterij laadt niet op, meestal door de temperatuur of omdat het geen originele iRobot-batterij is.", "Laad de robot op kamertemperatuur op en gebruik een originele iRobot-batterij."),
        "pl": ("Akumulator się nie ładuje", "Akumulator się nie ładuje, zwykle z powodu temperatury lub dlatego, że nie jest to oryginalny akumulator iRobot.", "Ładuj robota w temperaturze pokojowej i używaj oryginalnego akumulatora iRobot."),
        "pt": ("A bateria não carrega", "A bateria não carrega, normalmente devido à temperatura ou por não ser uma bateria original iRobot.", "Carregue o robô à temperatura ambiente e utilize uma bateria original iRobot."),
    },
    109: {
        "de": ("Dauerhafter Batteriefehler", "Die Batterie meldet einen Fehler, der nicht von selbst verschwindet.", "Batterie mindestens 15 Minuten herausnehmen und wieder einsetzen. Kommt der Fehler wieder, die Batterie ersetzen."),
        "es": ("Fallo permanente de la batería", "La batería indica un fallo que no desaparece por sí solo.", "Retire la batería durante al menos 15 minutos y vuelva a colocarla. Si el error vuelve, sustituya la batería."),
        "fr": ("Défaut permanent de la batterie", "La batterie signale un défaut qui ne disparaît pas de lui-même.", "Retirez la batterie pendant au moins 15 minutes, puis remettez-la en place. Si l'erreur revient, remplacez la batterie."),
        "it": ("Guasto permanente della batteria", "La batteria segnala un guasto che non si risolve da solo.", "Rimuovere la batteria per almeno 15 minuti e reinserirla. Se l'errore si ripresenta, sostituire la batteria."),
        "nl": ("Blijvende batterijstoring", "De batterij meldt een storing die niet vanzelf verdwijnt.", "Haal de batterij minstens 15 minuten uit de robot en plaats hem terug. Komt de fout terug, vervang dan de batterij."),
        "pl": ("Trwała usterka akumulatora", "Akumulator zgłasza usterkę, która nie ustępuje sama.", "Wyjmij akumulator na co najmniej 15 minut i włóż go ponownie. Jeśli błąd powróci, wymień akumulator."),
        "pt": ("Falha permanente da bateria", "A bateria indica uma falha que não desaparece sozinha.", "Retire a bateria durante pelo menos 15 minutos e volte a colocá-la. Se o erro voltar, substitua a bateria."),
    },
    110: {
        "de": ("Ungleichgewicht der Batteriezellen", "Die Batteriezellen sind nicht im Gleichgewicht.", "Die Batterie muss ersetzt werden. iRobot-Support kontaktieren."),
        "es": ("Desequilibrio de celdas de la batería", "Las celdas de la batería están desequilibradas.", "Es necesario sustituir la batería. Contacte con el soporte de iRobot."),
        "fr": ("Déséquilibre des cellules de la batterie", "Les cellules de la batterie sont déséquilibrées.", "La batterie doit être remplacée. Contactez le support iRobot."),
        "it": ("Squilibrio delle celle della batteria", "Le celle della batteria sono sbilanciate.", "La batteria deve essere sostituita. Contattare l'assistenza iRobot."),
        "nl": ("Onbalans in de batterijcellen", "De batterijcellen zijn niet in balans.", "De batterij moet worden vervangen. Neem contact op met iRobot-support."),
        "pl": ("Nierównowaga ogniw akumulatora", "Ogniwa akumulatora są niezrównoważone.", "Akumulator wymaga wymiany. Skontaktuj się z pomocą techniczną iRobot."),
        "pt": ("Desequilíbrio das células da bateria", "As células da bateria estão desequilibradas.", "A bateria tem de ser substituída. Contacte o suporte iRobot."),
    },
    111: {
        "de": ("Hardwarefehler der Batterie", "Die Batterie hat einen Hardwarefehler.", "Batterie 15 Minuten herausnehmen und wieder einsetzen. Kommt der Fehler wieder, den iRobot-Support wegen eines Batterieaustauschs kontaktieren."),
        "es": ("Fallo de hardware de la batería", "La batería tiene un fallo de hardware.", "Retire la batería durante 15 minutos y vuelva a colocarla. Si el error vuelve, contacte con el soporte de iRobot para sustituirla."),
        "fr": ("Défaut matériel de la batterie", "La batterie présente un défaut matériel.", "Retirez la batterie pendant 15 minutes, puis remettez-la en place. Si l'erreur revient, contactez le support iRobot pour la remplacer."),
        "it": ("Guasto hardware della batteria", "La batteria presenta un guasto hardware.", "Rimuovere la batteria per 15 minuti e reinserirla. Se l'errore si ripresenta, contattare l'assistenza iRobot per la sostituzione."),
        "nl": ("Hardwarestoring van de batterij", "De batterij heeft een hardwarestoring.", "Haal de batterij 15 minuten uit de robot en plaats hem terug. Komt de fout terug, neem dan contact op met iRobot-support voor vervanging."),
        "pl": ("Usterka sprzętowa akumulatora", "Akumulator ma usterkę sprzętową.", "Wyjmij akumulator na 15 minut i włóż go ponownie. Jeśli błąd powróci, skontaktuj się z pomocą techniczną iRobot w sprawie wymiany."),
        "pt": ("Falha de hardware da bateria", "A bateria tem uma falha de hardware.", "Retire a bateria durante 15 minutos e volte a colocá-la. Se o erro voltar, contacte o suporte iRobot para a substituir."),
    },
    114: {
        "de": ("Interner Batteriefehler", "Ein interner Batteriefehler wurde erkannt.", "iRobot-Support für einen Batterieaustausch kontaktieren."),
        "es": ("Fallo interno de batería", "Se ha detectado un fallo interno de la batería.", "Contacte con el soporte de iRobot para el reemplazo de la batería."),
        "fr": ("Défaillance interne de la batterie", "Une défaillance interne de la batterie a été détectée.", "Contactez le support iRobot pour un remplacement de la batterie."),
        "it": ("Guasto interno batteria", "È stato rilevato un guasto interno della batteria.", "Contattare l'assistenza iRobot per la sostituzione della batteria."),
        "nl": ("Interne batterijstoring", "Er is een interne batterijstoring gedetecteerd.", "Neem contact op met iRobot-support voor batterijvervanging."),
        "pl": ("Wewnętrzna usterka akumulatora", "Wykryto wewnętrzną usterkę akumulatora.", "Skontaktuj się z pomocą techniczną iRobot w sprawie wymiany akumulatora."),
        "pt": ("Falha interna da bateria", "Foi detetada uma falha interna da bateria.", "Contacte o suporte iRobot para substituição da bateria."),
    },
    115: {
        "de": ("Zellenausfall beim Laden", "Eine Batteriezelle ist während eines Ladezyklus ausgefallen.", "iRobot-Support für einen Batterieaustausch kontaktieren."),
        "es": ("Fallo de celda durante la carga", "Una celda de la batería falló durante un ciclo de carga.", "Contacte con el soporte de iRobot para el reemplazo de la batería."),
        "fr": ("Défaillance de cellule pendant la charge", "Une cellule de la batterie a défailli pendant un cycle de charge.", "Contactez le support iRobot pour un remplacement de la batterie."),
        "it": ("Guasto cella durante la ricarica", "Una cella della batteria ha ceduto durante un ciclo di ricarica.", "Contattare l'assistenza iRobot per la sostituzione della batteria."),
        "nl": ("Celstoring tijdens opladen", "Een batterijcel is uitgevallen tijdens een oplaadcyclus.", "Neem contact op met iRobot-support voor batterijvervanging."),
        "pl": ("Awaria ogniwa podczas ładowania", "Podczas ładowania uległo awarii ogniwo akumulatora.", "Skontaktuj się z pomocą techniczną iRobot w sprawie wymiany akumulatora."),
        "pt": ("Falha de célula durante o carregamento", "Uma célula da bateria falhou durante um ciclo de carregamento.", "Contacte o suporte iRobot para substituição da bateria."),
    },
    117: {
        "de": ("Batterie nicht erkannt", "Der Roboter erkennt die Batterie nicht als Original-Batterie von iRobot.", "Eine Original-Batterie von iRobot verwenden."),
        "es": ("Batería no reconocida", "El robot no reconoce la batería como una batería original de iRobot.", "Utilice una batería original de iRobot."),
        "fr": ("Batterie non reconnue", "Le robot ne reconnaît pas la batterie comme une batterie d'origine iRobot.", "Utilisez une batterie d'origine iRobot."),
        "it": ("Batteria non riconosciuta", "Il robot non riconosce la batteria come batteria originale iRobot.", "Utilizzare una batteria originale iRobot."),
        "nl": ("Batterij niet herkend", "De robot herkent de batterij niet als originele iRobot-batterij.", "Gebruik een originele iRobot-batterij."),
        "pl": ("Akumulator nierozpoznany", "Robot nie rozpoznaje akumulatora jako oryginalnego akumulatora iRobot.", "Używaj oryginalnego akumulatora iRobot."),
        "pt": ("Bateria não reconhecida", "O robô não reconhece a bateria como uma bateria original iRobot.", "Utilize uma bateria original iRobot."),
    },
    119: {
        "de": ("Zeitüberschreitung beim Laden", "Der Ladezyklus hat eine Zeitüberschreitung erreicht.", "Ladekontakte der Station prüfen und den Ladezyklus erneut starten."),
        "es": ("Tiempo de carga agotado", "El ciclo de carga agotó el tiempo de espera.", "Compruebe los contactos de la base e intente reiniciar el ciclo de carga."),
        "fr": ("Délai de charge dépassé", "Le cycle de charge a dépassé le délai.", "Vérifiez les contacts de la base et essayez de relancer le cycle de charge."),
        "it": ("Timeout di ricarica", "Il ciclo di ricarica è andato in timeout.", "Controllare i contatti della base e provare a riavviare il ciclo di ricarica."),
        "nl": ("Time-out bij opladen", "De oplaadcyclus kreeg een time-out.", "Controleer de laadcontacten van het station en probeer de oplaadcyclus opnieuw te starten."),
        "pl": ("Przekroczony czas ładowania", "Cykl ładowania przekroczył dozwolony czas.", "Sprawdź styki stacji i spróbuj ponownie uruchomić cykl ładowania."),
        "pt": ("Tempo de carregamento esgotado", "O ciclo de carregamento excedeu o tempo limite.", "Verifique os contactos da base e tente reiniciar o ciclo de carregamento."),
    },
    120: {
        "de": ("Batterie nicht ladebereit", "Die Batterie meldet einen Fehler oder ist nicht bereit zum Laden.", "Batterie für 15 Minuten herausnehmen, wieder einsetzen und erneut laden."),
        "es": ("Batería no lista para cargar", "La batería indica un error o no está lista para cargar.", "Retire la batería durante 15 minutos, vuelva a colocarla y cargue de nuevo."),
        "fr": ("Batterie pas prête à charger", "La batterie signale une erreur ou n'est pas prête à être chargée.", "Retirez la batterie pendant 15 minutes, remettez-la en place et rechargez."),
        "it": ("Batteria non pronta per la ricarica", "La batteria segnala un errore o non è pronta per la ricarica.", "Rimuovere la batteria per 15 minuti, reinserirla e ricaricare."),
        "nl": ("Batterij niet klaar om te laden", "De batterij meldt een fout of is niet klaar om te laden.", "Haal de batterij 15 minuten uit de robot, plaats hem terug en laad opnieuw."),
        "pl": ("Akumulator niegotowy do ładowania", "Akumulator zgłasza błąd lub nie jest gotowy do ładowania.", "Wyjmij akumulator na 15 minut, włóż go ponownie i naładuj."),
        "pt": ("Bateria não pronta para carregar", "A bateria indica um erro ou não está pronta para carregar.", "Retire a bateria durante 15 minutos, volte a colocá-la e carregue novamente."),
    },
    121: {
        "de": ("In der Basis, lädt aber nicht", "Der Roboter steht auf der Basis, lädt aber nicht.", "Ladekontakte am Roboter und an der Basis reinigen."),
        "es": ("En la base pero sin cargar", "El robot está en su base pero no se carga.", "Limpie los contactos de carga del robot y de la base."),
        "fr": ("Sur la base mais ne charge pas", "Le robot est sur sa base mais ne charge pas.", "Nettoyez les contacts de charge du robot et de la base."),
        "it": ("Sulla base ma non in ricarica", "Il robot è sulla base ma non si ricarica.", "Pulire i contatti di ricarica del robot e della base."),
        "nl": ("In het basisstation maar laadt niet", "De robot staat in het basisstation maar laadt niet.", "Reinig de laadcontacten op de robot en op het basisstation."),
        "pl": ("Na stacji, ale się nie ładuje", "Robot stoi na stacji, ale się nie ładuje.", "Wyczyść styki ładowania na robocie i na stacji."),
        "pt": ("Na base mas sem carregar", "O robô está na base mas não está a carregar.", "Limpe os contactos de carregamento do robô e da base."),
    },
}

#: {lang: {code: {label, description, action}}}, the shape the lookup reads.
ERROR_CATALOGUE_TRANSLATIONS: Final[dict[str, dict[int, dict[str, str]]]] = {}
for _code, _by_lang in _TEXTS.items():
    for _lang, (_label, _description, _action) in _by_lang.items():
        ERROR_CATALOGUE_TRANSLATIONS.setdefault(_lang, {})[_code] = {
            "label": _label,
            "description": _description,
            "action": _action,
        }


_CLEANING_HEAD: Final[dict[str, tuple[str, str]]] = {
    "de": ("Der eingesetzte Reinigungskopf passt nicht zu diesem Roboter. Beschädigt ist nichts.", "Den Reinigungskopf für dieses Robotermodell einsetzen."),
    "es": ("El cabezal de limpieza instalado no es compatible con este robot. No hay ningún daño.", "Instale el cabezal de limpieza diseñado para este modelo de robot."),
    "fr": ("La tête de nettoyage installée n'est pas compatible avec ce robot. Rien n'est endommagé.", "Installez la tête de nettoyage prévue pour ce modèle de robot."),
    "it": ("La testina di pulizia montata non è compatibile con questo robot. Non c'è alcun danno.", "Montare la testina di pulizia prevista per questo modello di robot."),
    "nl": ("De geplaatste schoonmaakkop past niet bij deze robot. Er is niets beschadigd.", "Plaats de schoonmaakkop die voor dit robotmodel bedoeld is."),
    "pl": ("Zamontowana głowica czyszcząca nie pasuje do tego robota. Nic nie jest uszkodzone.", "Zamontuj głowicę czyszczącą przeznaczoną dla tego modelu robota."),
    "pt": ("A cabeça de limpeza instalada não é compatível com este robô. Nada está danificado.", "Instale a cabeça de limpeza destinada a este modelo de robô."),
}

_CONTACTS_ACTION: Final[dict[str, str]] = {
    "de": "Station 60 Sekunden vom Strom trennen. Die Metall-Ladekontakte an Roboter und Station mit einem leicht feuchten Melaminschwamm oder Tuch reinigen, bis sie glänzen, dann die Station einstecken und den Roboter wieder aufsetzen.",
    "es": "Desenchufe la base durante 60 segundos. Limpie los contactos metálicos de carga del robot y de la base con una esponja de melamina o un paño ligeramente húmedos hasta que brillen; después enchufe la base y vuelva a colocar el robot.",
    "fr": "Débranchez la base pendant 60 secondes. Nettoyez les contacts de charge métalliques du robot et de la base avec une éponge mélamine ou un chiffon légèrement humide jusqu'à ce qu'ils brillent, puis rebranchez la base et replacez le robot.",
    "it": "Scollegare la base per 60 secondi. Pulire i contatti di ricarica metallici del robot e della base con una spugna in melamina o un panno leggermente umidi finché non brillano, poi ricollegare la base e riposizionare il robot.",
    "nl": "Haal de stekker van het basisstation 60 seconden uit het stopcontact. Reinig de metalen laadcontacten van de robot en het basisstation met een licht vochtige melaminespons of doek tot ze glanzen, steek de stekker weer in en zet de robot terug.",
    "pl": "Odłącz stację od zasilania na 60 sekund. Wyczyść metalowe styki ładowania robota i stacji lekko wilgotną gąbką melaminową lub ściereczką, aż będą błyszczeć, a następnie podłącz stację i odstaw na nią robota.",
    "pt": "Desligue a base da tomada durante 60 segundos. Limpe os contactos metálicos de carregamento do robô e da base com uma esponja de melamina ou um pano ligeiramente húmidos até brilharem; depois volte a ligar a base e coloque o robô.",
}

_REFILL: Final[dict[str, str]] = {
    "de": "Die Station kann den Roboter nicht nachfüllen, oft weil die Ladekontakte verschmutzt sind.",
    "es": "La base no puede rellenar el robot, a menudo porque los contactos de carga están sucios.",
    "fr": "La base ne peut pas remplir le robot, souvent parce que les contacts de charge sont sales.",
    "it": "La base non riesce a rifornire il robot, spesso perché i contatti di ricarica sono sporchi.",
    "nl": "Het basisstation kan de robot niet bijvullen, vaak omdat de laadcontacten vuil zijn.",
    "pl": "Stacja nie może uzupełnić wody w robocie, często dlatego, że styki ładowania są zabrudzone.",
    "pt": "A base não consegue reabastecer o robô, muitas vezes porque os contactos de carregamento estão sujos.",
}

_NOT_CHARGING: Final[dict[str, str]] = {
    "de": "Der Roboter lädt auf der Station nicht richtig, oft weil die Ladekontakte verschmutzt sind.",
    "es": "El robot no se carga correctamente en la base, a menudo porque los contactos de carga están sucios.",
    "fr": "Le robot ne se charge pas correctement sur sa base, souvent parce que les contacts de charge sont sales.",
    "it": "Il robot non si ricarica correttamente sulla base, spesso perché i contatti di ricarica sono sporchi.",
    "nl": "De robot laadt niet goed op in het basisstation, vaak omdat de laadcontacten vuil zijn.",
    "pl": "Robot nie ładuje się prawidłowo na stacji, często dlatego, że styki ładowania są zabrudzone.",
    "pt": "O robô não carrega corretamente na base, muitas vezes porque os contactos de carregamento estão sujos.",
}

# (generation, code) -> language -> (description, action)
_GUIDE_TEXTS: Final[dict[tuple[str, int], dict[str, tuple[str, str]]]] = {
    ("classic", 2): {
        "de": ("Die Bürsten können sich nicht drehen, meist weil Haare oder Schmutz um sie oder ihre Enden gewickelt sind.", "Bürsten herausnehmen und Haare und Schmutz von den Bürsten, ihren Endkappen und Lagern entfernen. Wieder einsetzen und neu starten. Kommt der Fehler nach der Reinigung wieder, müssen die Bürsten eventuell ersetzt werden."),
        "es": ("Los cepillos no pueden girar, normalmente porque tienen pelos o suciedad enrollados en ellos o en sus extremos.", "Retire los cepillos y elimine los pelos y la suciedad de los cepillos, sus tapas y sus cojinetes. Vuelva a colocarlos y empiece de nuevo. Si el error vuelve tras la limpieza, puede que haya que sustituir los cepillos."),
        "fr": ("Les brosses ne peuvent pas tourner, généralement parce que des cheveux ou des débris sont enroulés autour d'elles ou de leurs extrémités.", "Retirez les brosses et enlevez les cheveux et les débris des brosses, de leurs embouts et de leurs paliers. Remettez-les en place et relancez. Si l'erreur revient après le nettoyage, les brosses doivent peut-être être remplacées."),
        "it": ("Le spazzole non riescono a girare, di solito perché capelli o sporco sono avvolti attorno a esse o alle loro estremità.", "Rimuovere le spazzole e togliere capelli e sporco dalle spazzole, dai loro tappi e cuscinetti. Reinserirle e riavviare. Se l'errore si ripresenta dopo la pulizia, potrebbe essere necessario sostituire le spazzole."),
        "nl": ("De borstels kunnen niet draaien, meestal omdat er haren of vuil om de borstels of hun uiteinden zitten.", "Haal de borstels eruit en verwijder haren en vuil van de borstels, hun eindkappen en lagers. Plaats ze terug en start opnieuw. Komt de fout na het reinigen terug, dan moeten de borstels misschien worden vervangen."),
        "pl": ("Szczotki nie mogą się obracać, zwykle dlatego, że na nie lub na ich końce nawinęły się włosy lub zanieczyszczenia.", "Wyjmij szczotki i usuń włosy oraz zanieczyszczenia ze szczotek, ich zaślepek i łożysk. Włóż je z powrotem i uruchom ponownie. Jeśli błąd wróci po czyszczeniu, szczotki mogą wymagać wymiany."),
        "pt": ("As escovas não conseguem rodar, normalmente porque há cabelos ou sujidade enrolados nelas ou nas suas extremidades.", "Retire as escovas e remova os cabelos e a sujidade das escovas, das suas tampas e dos rolamentos. Volte a colocá-las e recomece. Se o erro voltar após a limpeza, pode ser necessário substituir as escovas."),
    },
    ("classic", 36): {
        "de": ("Der Auffangbehälter wurde nicht vollständig in die Clean Base geleert, oder Staub auf den Sensoren für einen vollen Behälter lässt ihn voll erscheinen.", "Auffangbehälter leeren und Filter reinigen. Schmutz aus der Öffnung zwischen den Sensoren für einen vollen Behälter und dahinter, wo der Behälter sitzt, entfernen. Die Sensoren am Roboter und die Sensorfenster auf beiden Seiten des Behälters innen und außen mit einem weichen, trockenen Tuch abwischen. Angelaufene Ladekontakte mit einem Melaminschwamm oder feuchten Tuch reinigen. Kommt der Fehler immer wieder, iRobot-Support kontaktieren."),
        "es": ("El depósito no se vació por completo en la Clean Base, o el polvo en los sensores de depósito lleno hace que parezca lleno.", "Vacíe el depósito y limpie el filtro. Retire la suciedad de la abertura entre los sensores de depósito lleno y de la zona de detrás, donde va el depósito. Limpie los sensores del robot y las ventanas de los sensores a ambos lados del depósito, por dentro y por fuera, con un paño suave y seco. Frote los contactos de carga deslucidos con una esponja de melamina o un paño húmedo. Si el error vuelve una y otra vez, contacte con el soporte de iRobot."),
        "fr": ("Le bac n'a pas été entièrement vidé dans la Clean Base, ou de la poussière sur les capteurs de bac plein le fait paraître plein.", "Videz le bac et nettoyez le filtre. Retirez les débris de l'ouverture entre les capteurs de bac plein et de l'espace derrière, où se loge le bac. Essuyez les capteurs du robot et les fenêtres des capteurs des deux côtés du bac, à l'intérieur et à l'extérieur, avec un chiffon doux et sec. Frottez les contacts de charge ternis avec une éponge mélamine ou un chiffon humide. Si l'erreur revient sans cesse, contactez le support iRobot."),
        "it": ("Il contenitore non è stato svuotato completamente nella Clean Base, oppure la polvere sui sensori di contenitore pieno lo fa risultare pieno.", "Svuotare il contenitore e pulire il filtro. Rimuovere lo sporco dall'apertura tra i sensori di contenitore pieno e dallo spazio dietro, dove si trova il contenitore. Pulire i sensori sul robot e le finestre dei sensori su entrambi i lati del contenitore, dentro e fuori, con un panno morbido e asciutto. Strofinare i contatti di ricarica opachi con una spugna in melamina o un panno umido. Se l'errore si ripresenta continuamente, contattare l'assistenza iRobot."),
        "nl": ("De opvangbak is niet volledig in de Clean Base geleegd, of stof op de sensoren voor een volle opvangbak laat hem vol lijken.", "Leeg de opvangbak en reinig het filter. Verwijder vuil uit de opening tussen de sensoren voor een volle opvangbak en uit de ruimte erachter, waar de opvangbak zit. Veeg de sensoren op de robot en de sensorvensters aan beide kanten van de opvangbak, binnen en buiten, af met een zachte, droge doek. Schrob doffe laadcontacten met een melaminespons of vochtige doek. Komt de fout steeds terug, neem dan contact op met iRobot-support."),
        "pl": ("Pojemnik nie został całkowicie opróżniony do stacji Clean Base albo kurz na czujnikach zapełnienia sprawia, że wydaje się pełny.", "Opróżnij pojemnik i wyczyść filtr. Usuń zanieczyszczenia z otworu między czujnikami zapełnienia pojemnika i z miejsca za nim, gdzie znajduje się pojemnik. Przetrzyj czujniki na robocie oraz okienka czujników po obu stronach pojemnika, od wewnątrz i od zewnątrz, miękką, suchą ściereczką. Zmatowiałe styki ładowania wyczyść gąbką melaminową lub wilgotną ściereczką. Jeśli błąd wciąż powraca, skontaktuj się z pomocą techniczną iRobot."),
        "pt": ("O depósito não foi esvaziado por completo na Clean Base, ou o pó nos sensores de depósito cheio faz com que pareça cheio.", "Esvazie o depósito e limpe o filtro. Retire a sujidade da abertura entre os sensores de depósito cheio e do espaço atrás dela, onde fica o depósito. Limpe os sensores do robô e as janelas dos sensores de ambos os lados do depósito, por dentro e por fora, com um pano macio e seco. Esfregue os contactos de carregamento baços com uma esponja de melamina ou um pano húmido. Se o erro voltar repetidamente, contacte o suporte iRobot."),
    },
    ("classic", 76): {
        "de": ("Der Roboter konnte ein Software-Update nicht installieren und muss neu gestartet werden.", "Roboter neu starten; die Tastenfolge für das Modell steht in seiner Bedienungsanleitung. Kommt der Fehler wieder, iRobot-Support kontaktieren."),
        "es": ("El robot no ha podido instalar una actualización de software y necesita reiniciarse.", "Reinicie el robot; el manual indica la secuencia de botones de su modelo. Si el error vuelve, contacte con el soporte de iRobot."),
        "fr": ("Le robot n'a pas pu installer une mise à jour logicielle et doit être redémarré.", "Redémarrez le robot ; son manuel indique la séquence de boutons pour votre modèle. Si l'erreur revient, contactez le support iRobot."),
        "it": ("Il robot non è riuscito a installare un aggiornamento software e deve essere riavviato.", "Riavviare il robot; il manuale indica la sequenza di tasti per il modello. Se l'errore si ripresenta, contattare l'assistenza iRobot."),
        "nl": ("De robot kon een software-update niet installeren en moet opnieuw worden opgestart.", "Start de robot opnieuw op; de handleiding geeft de knoppenvolgorde voor uw model. Komt de fout terug, neem dan contact op met iRobot-support."),
        "pl": ("Robot nie mógł zainstalować aktualizacji oprogramowania i wymaga ponownego uruchomienia.", "Uruchom robota ponownie; instrukcja obsługi podaje sekwencję przycisków dla danego modelu. Jeśli błąd powróci, skontaktuj się z pomocą techniczną iRobot."),
        "pt": ("O robô não conseguiu instalar uma atualização de software e tem de ser reiniciado.", "Reinicie o robô; o manual indica a sequência de botões do seu modelo. Se o erro voltar, contacte o suporte iRobot."),
    },
    ("classic", 278): _CLEANING_HEAD,
    ("classic", 1019): _CLEANING_HEAD,
    ("classic", 457): {lang: (_REFILL[lang], _CONTACTS_ACTION[lang]) for lang in _CONTACTS_ACTION},
    ("classic", 502): {lang: (_NOT_CHARGING[lang], _CONTACTS_ACTION[lang]) for lang in _CONTACTS_ACTION},
    ("prime", 44): {
        "de": ("Die Pumpe, die das Wischpad befeuchtet, startet beim Beginn eines Saug- und Wischauftrags eventuell nicht.", "Roboter außerhalb der Station neu starten: Ein/Aus-Taste 10 Sekunden halten, dann 3 Sekunden zum Einschalten. Kommt der Fehler wieder, den Auffangbehälter herausnehmen, die Metallkontakte an Behälter und Roboter reinigen, prüfen, ob beide Kontakte am Roboter gleich hoch stehen, und den Behälter einsetzen, bis beide Riegel einrasten. Bleibt der Fehler, iRobot-Support kontaktieren."),
        "es": ("Puede que la bomba que humedece la mopa no arranque al comenzar una tarea de aspirado y fregado.", "Reinicie el robot fuera de la base: mantenga pulsado el botón de encendido 10 segundos y luego 3 segundos para encenderlo. Si el error vuelve, retire el depósito, limpie los contactos metálicos del depósito y del robot, compruebe que los dos contactos del robot están a la misma altura y vuelva a colocar el depósito hasta que encajen ambos cierres. Si persiste, contacte con el soporte de iRobot."),
        "fr": ("La pompe qui humidifie la lingette risque de ne pas démarrer au début d'une tâche d'aspiration et de lavage.", "Redémarrez le robot hors de la base : maintenez le bouton marche/arrêt 10 secondes, puis 3 secondes pour l'allumer. Si l'erreur revient, retirez le bac, nettoyez les contacts métalliques du bac et du robot, vérifiez que les deux contacts du robot sont à la même hauteur et remettez le bac jusqu'à ce que les deux loquets s'enclenchent. Si elle persiste, contactez le support iRobot."),
        "it": ("La pompa che inumidisce il panno potrebbe non avviarsi all'inizio di un lavoro di aspirazione e lavaggio.", "Riavviare il robot fuori dalla base: tenere premuto il tasto di accensione per 10 secondi, poi per 3 secondi per accenderlo. Se l'errore si ripresenta, rimuovere il contenitore, pulire i contatti metallici del contenitore e del robot, verificare che i due contatti del robot siano alla stessa altezza e reinserire il contenitore finché entrambi i fermi scattano. Se persiste, contattare l'assistenza iRobot."),
        "nl": ("De pomp die het dweilpad bevochtigt, start mogelijk niet aan het begin van een zuig- en dweiltaak.", "Start de robot opnieuw op buiten het basisstation: houd de aan/uit-knop 10 seconden ingedrukt en daarna 3 seconden om hem in te schakelen. Komt de fout terug, haal dan de opvangbak eruit, reinig de metalen contacten van de opvangbak en de robot, controleer of beide contacten op de robot even hoog staan en plaats de opvangbak terug tot beide vergrendelingen vastklikken. Blijft de fout, neem dan contact op met iRobot-support."),
        "pl": ("Pompa zwilżająca nakładkę może się nie uruchomić na początku zadania odkurzania i mopowania.", "Uruchom robota ponownie poza stacją: przytrzymaj przycisk zasilania przez 10 sekund, a następnie przez 3 sekundy, aby go włączyć. Jeśli błąd powróci, wyjmij pojemnik, wyczyść metalowe styki pojemnika i robota, sprawdź, czy oba styki na robocie są na tej samej wysokości, i włóż pojemnik tak, aby oba zatrzaski się zatrzasnęły. Jeśli błąd nie ustępuje, skontaktuj się z pomocą techniczną iRobot."),
        "pt": ("A bomba que humedece a mopa pode não arrancar no início de uma tarefa de aspiração e lavagem.", "Reinicie o robô fora da base: mantenha o botão de ligar premido durante 10 segundos e depois 3 segundos para o ligar. Se o erro voltar, retire o depósito, limpe os contactos metálicos do depósito e do robô, verifique se os dois contactos do robô estão à mesma altura e volte a colocar o depósito até ambos os fechos encaixarem. Se persistir, contacte o suporte iRobot."),
    },
    ("prime", 360): {
        "de": ("Der Roboter kann nicht mit seiner Station kommunizieren, deshalb leert die Station den Behälter nicht.", "Prüfen, ob die Station Strom hat. Das Sensorfenster der Station und den Stoßfänger des Roboters mit einem sauberen, trockenen Tuch abwischen und die Ladekontakte an beiden reinigen. Dann den Roboter aus etwa 2,5 m Entfernung nach Hause schicken; bleibt der Fehler, ihn neu starten."),
        "es": ("El robot no puede comunicarse con su base, así que la base no vacía el depósito.", "Compruebe que la base recibe corriente. Limpie la ventana del sensor de acoplamiento de la base y el parachoques del robot con un paño limpio y seco, y limpie los contactos de carga de ambos. Después envíe el robot a la base desde unos 2,5 m; si el error persiste, reinícielo."),
        "fr": ("Le robot ne peut pas communiquer avec sa base, qui ne vide donc pas le bac.", "Vérifiez que la base est alimentée. Essuyez la fenêtre du capteur d'accueil de la base et le pare-chocs du robot avec un chiffon propre et sec, puis nettoyez les contacts de charge des deux. Renvoyez ensuite le robot à la base depuis environ 2,5 m ; si l'erreur persiste, redémarrez-le."),
        "it": ("Il robot non riesce a comunicare con la sua base, quindi la base non svuota il contenitore.", "Verificare che la base sia alimentata. Pulire la finestra del sensore di aggancio della base e il paraurti del robot con un panno pulito e asciutto e pulire i contatti di ricarica di entrambi. Poi rimandare il robot alla base da circa 2,5 m; se l'errore persiste, riavviarlo."),
        "nl": ("De robot kan niet communiceren met zijn basisstation, dus het basisstation leegt de opvangbak niet.", "Controleer of het basisstation stroom heeft. Veeg het sensorvenster van het basisstation en de bumper van de robot af met een schone, droge doek en reinig de laadcontacten van beide. Stuur de robot daarna vanaf ongeveer 2,5 m terug naar het basisstation; start hem opnieuw op als de fout blijft."),
        "pl": ("Robot nie może komunikować się ze swoją stacją, więc stacja nie opróżnia pojemnika.", "Sprawdź, czy stacja ma zasilanie. Przetrzyj okienko czujnika dokowania na stacji i zderzak robota czystą, suchą ściereczką oraz wyczyść styki ładowania na obu. Następnie odeślij robota do stacji z odległości około 2,5 m; jeśli błąd nie ustąpi, uruchom go ponownie."),
        "pt": ("O robô não consegue comunicar com a sua base, por isso a base não esvazia o depósito.", "Verifique se a base tem corrente. Limpe a janela do sensor de acoplamento da base e o para-choques do robô com um pano limpo e seco, e limpe os contactos de carregamento de ambos. Depois envie o robô para a base a partir de cerca de 2,5 m; se o erro persistir, reinicie-o."),
    },
}

#: {lang: {(generation, code): {description, action}}}.
GUIDE_ERROR_TRANSLATIONS: Final[dict[str, dict[tuple[str, int], dict[str, str]]]] = {}
for _key, _guide_by_lang in _GUIDE_TEXTS.items():
    for _guide_lang, (_guide_description, _guide_action) in _guide_by_lang.items():
        GUIDE_ERROR_TRANSLATIONS.setdefault(_guide_lang, {})[_key] = {
            "description": _guide_description,
            "action": _guide_action,
        }
