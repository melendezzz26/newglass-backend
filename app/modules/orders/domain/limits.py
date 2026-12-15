MAX_ORDER_UNITS = 500
# Mayor medida (ancho, alto o diámetro) que el optimizador puede rasterizar
# (rotation.INTERNAL_MAX_DIMENSION_MM). Una pieza mayor se guardaba, pero
# ninguna optimización podía cortarla: ahora se rechaza al registrar el pedido.
MAX_PIECE_EXTENT_MM = 4000
# Menor medida aceptada al registrar (ancho, alto o diámetro). Una pieza de
# 0,5 mm no se puede cortar en un taller real: se rechaza con un mensaje claro.
MIN_PIECE_EXTENT_MM = 10
