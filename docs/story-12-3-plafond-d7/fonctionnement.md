# Fonctionnement — plafond D7

Le score considère qu’un couvercle existe quand `T(850 hPa) − T(haut de couche) >= 1 °C`.
La valeur est portée par `LowLayer.inversion_c`. Pour le brouillard au sol, la même propriété
est mesurée par `T850 − T2m`.

```text
profil vallée -> LowLayer.inversion_c -> seuil 1 °C -> plafond D7 ou score libre
                                      \
                                       -> API inversion_detected

T850 - T2m -> valley_inversion_c -> API + boost de composante si > 3 °C
```

Un écart inférieur à 1 °C, nul, négatif ou absent déclenche le plafond à 39. Un écart d’au
moins 1 °C ne déclenche pas ce plafond, même si l’air de vallée est plus chaud que l’air à 850 hPa.
La détection de couche et le calcul des mesures ne changent pas.
