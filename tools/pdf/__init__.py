"""Tools that read generated report artifacts back, rather than trusting the writer.

Nothing in this package may import the bridge or reach the network: it takes bytes and
returns what a reader would actually see. That keeps the evidence checks honest and cheap
enough to run on every acceptance pass.
"""
