"""Generate the fictional demo inputs when the local prototype needs them."""


def _document(sections):
    body = "\n\n".join("\n".join((f"[{section}]", *rows)) for section, rows in sections)
    return (body + "\n").encode("ascii")


def demo_inputs():
    junctions = ("J1", "J2")
    pipes = (("P1", "R1", "J1", 120), ("P2", "J1", "J2", 150))
    network = _document((
        ("TITLE", ("MSX-Agent fictional teaching network",)),
        ("JUNCTIONS", tuple(f"{node} 0 1" for node in junctions)),
        ("RESERVOIRS", ("R1 30",)),
        ("PIPES", tuple(f"{pipe} {start} {end} {length} 100 120 0 OPEN" for pipe, start, end, length in pipes)),
        ("TIMES", ("Duration 04:00", "Hydraulic Timestep 00:05", "Quality Timestep 00:01",
                   "Report Timestep 01:00", "Report Start 00:00", "Statistic NONE")),
        ("OPTIONS", ("Units LPS", "Headloss H-W", "Quality NONE")),
        ("END", ()),
    ))

    species = ("A", "B")
    reaction_rates = ("RATE A -K*A", "RATE B K*A")
    reactions = _document((
        ("TITLE", ("Fictional first-order conversion of A to B",)),
        ("OPTIONS", ("AREA_UNITS M2", "RATE_UNITS HR", "SOLVER RK5", "TIMESTEP 60",
                     "RTOL 0.001", "ATOL 0.0001")),
        ("SPECIES", tuple(f"BULK {name} MG" for name in species)),
        ("COEFFICIENTS", ("CONSTANT K 0.2",)),
        ("PIPES", reaction_rates),
        ("TANKS", reaction_rates),
        ("QUALITY", ("GLOBAL A 1.0", "GLOBAL B 0.0")),
        ("REPORT", ("NODES J2", *(f"SPECIES {name} YES" for name in species))),
    ))
    return network, reactions
