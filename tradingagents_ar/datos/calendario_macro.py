"""Fechas de publicación de datos que mueven el mercado (cargadas a mano desde las fuentes oficiales).

Fuentes (consultadas el 21/12/2026):
- INDEC, calendario de difusión del primer semestre de 2027 (IPC, EMAE, intercambio comercial).
- Reserva Federal, calendario de reuniones del FOMC 2027 (el anuncio de tasa es el segundo día).
- BLS (EE.UU.), calendarios de publicación del CPI y del informe de empleo (Employment Situation) 2027.
Hay que agregar el segundo semestre de INDEC cuando se publique ese calendario (mediados de 2027).
"""

EVENTOS = [
    # INDEC (16:00 hora argentina)
    ("2027-01-14", "AR", "Inflación (IPC) de diciembre 2026", "INDEC", "16:00"),
    ("2027-01-20", "AR", "Intercambio comercial de diciembre 2026", "INDEC", "16:00"),
    ("2027-01-21", "AR", "Actividad económica (EMAE) de noviembre 2026", "INDEC", "16:00"),
    ("2027-02-12", "AR", "Inflación (IPC) de enero 2027", "INDEC", "16:00"),
    ("2027-02-19", "AR", "Intercambio comercial de enero 2027", "INDEC", "16:00"),
    ("2027-02-23", "AR", "Actividad económica (EMAE) de diciembre 2026", "INDEC", "16:00"),
    ("2027-03-12", "AR", "Inflación (IPC) de febrero 2027", "INDEC", "16:00"),
    ("2027-03-19", "AR", "Intercambio comercial de febrero 2027", "INDEC", "16:00"),
    ("2027-03-23", "AR", "Actividad económica (EMAE) de enero 2027", "INDEC", "16:00"),
    ("2027-04-15", "AR", "Inflación (IPC) de marzo 2027", "INDEC", "16:00"),
    ("2027-04-20", "AR", "Intercambio comercial de marzo 2027", "INDEC", "16:00"),
    ("2027-04-22", "AR", "Actividad económica (EMAE) de febrero 2027", "INDEC", "16:00"),
    ("2027-05-13", "AR", "Inflación (IPC) de abril 2027", "INDEC", "16:00"),
    ("2027-05-19", "AR", "Intercambio comercial de abril 2027", "INDEC", "16:00"),
    ("2027-05-20", "AR", "Actividad económica (EMAE) de marzo 2027", "INDEC", "16:00"),
    ("2027-06-11", "AR", "Inflación (IPC) de mayo 2027", "INDEC", "16:00"),
    ("2027-06-22", "AR", "Intercambio comercial de mayo 2027", "INDEC", "16:00"),
    ("2027-06-29", "AR", "Actividad económica (EMAE) de abril 2027", "INDEC", "16:00"),
    # Reserva Federal: decisión de tasa (15:00 hora de Washington; en Argentina, 16:00 en invierno de EE.UU. y 15:00 en verano)
    ("2027-01-27", "EEUU", "Decisión de tasa de la Reserva Federal (FOMC)", "Fed", None),
    ("2027-03-17", "EEUU", "Decisión de tasa de la Fed (FOMC) con proyecciones", "Fed", None),
    ("2027-04-28", "EEUU", "Decisión de tasa de la Reserva Federal (FOMC)", "Fed", None),
    ("2027-06-09", "EEUU", "Decisión de tasa de la Fed (FOMC) con proyecciones", "Fed", None),
    ("2027-07-28", "EEUU", "Decisión de tasa de la Reserva Federal (FOMC)", "Fed", None),
    ("2027-09-15", "EEUU", "Decisión de tasa de la Fed (FOMC) con proyecciones", "Fed", None),
    ("2027-10-27", "EEUU", "Decisión de tasa de la Reserva Federal (FOMC)", "Fed", None),
    ("2027-11-17", "EEUU", "Decisión de tasa de la Fed (FOMC) con proyecciones", "Fed", None),
    # Inflación de EE.UU. (8:30 hora de Washington)
    ("2027-01-13", "EEUU", "Inflación de EE.UU. (CPI) de diciembre 2026", "BLS", None),
    ("2027-02-11", "EEUU", "Inflación de EE.UU. (CPI) de enero 2027", "BLS", None),
    ("2027-03-10", "EEUU", "Inflación de EE.UU. (CPI) de febrero 2027", "BLS", None),
    ("2027-04-13", "EEUU", "Inflación de EE.UU. (CPI) de marzo 2027", "BLS", None),
    ("2027-05-12", "EEUU", "Inflación de EE.UU. (CPI) de abril 2027", "BLS", None),
    ("2027-06-10", "EEUU", "Inflación de EE.UU. (CPI) de mayo 2027", "BLS", None),
    ("2027-07-14", "EEUU", "Inflación de EE.UU. (CPI) de junio 2027", "BLS", None),
    ("2027-08-11", "EEUU", "Inflación de EE.UU. (CPI) de julio 2027", "BLS", None),
    ("2027-09-14", "EEUU", "Inflación de EE.UU. (CPI) de agosto 2027", "BLS", None),
    ("2027-10-14", "EEUU", "Inflación de EE.UU. (CPI) de septiembre 2027", "BLS", None),
    ("2027-11-10", "EEUU", "Inflación de EE.UU. (CPI) de octubre 2027", "BLS", None),
    ("2027-12-10", "EEUU", "Inflación de EE.UU. (CPI) de noviembre 2027", "BLS", None),
    # Empleo de EE.UU. (8:30 hora de Washington)
    ("2027-01-08", "EEUU", "Empleo de EE.UU. (nóminas) de diciembre 2026", "BLS", None),
    ("2027-02-05", "EEUU", "Empleo de EE.UU. (nóminas) de enero 2027", "BLS", None),
    ("2027-03-05", "EEUU", "Empleo de EE.UU. (nóminas) de febrero 2027", "BLS", None),
    ("2027-04-02", "EEUU", "Empleo de EE.UU. (nóminas) de marzo 2027", "BLS", None),
    ("2027-05-07", "EEUU", "Empleo de EE.UU. (nóminas) de abril 2027", "BLS", None),
    ("2027-06-04", "EEUU", "Empleo de EE.UU. (nóminas) de mayo 2027", "BLS", None),
    ("2027-07-02", "EEUU", "Empleo de EE.UU. (nóminas) de junio 2027", "BLS", None),
    ("2027-08-06", "EEUU", "Empleo de EE.UU. (nóminas) de julio 2027", "BLS", None),
    ("2027-09-03", "EEUU", "Empleo de EE.UU. (nóminas) de agosto 2027", "BLS", None),
    ("2027-10-08", "EEUU", "Empleo de EE.UU. (nóminas) de septiembre 2027", "BLS", None),
    ("2027-11-05", "EEUU", "Empleo de EE.UU. (nóminas) de octubre 2027", "BLS", None),
    ("2027-12-03", "EEUU", "Empleo de EE.UU. (nóminas) de noviembre 2027", "BLS", None),
]
