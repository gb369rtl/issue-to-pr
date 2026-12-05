"""One sentence for a run that costs nothing to a provider, so every place that would show a price says the same."""

# A model on this machine or this network (the local: provider, agentllm's Usage.billing == "local"): there is no
# bill, so a product shows this instead of "$0.00", which would read as a measured price.
NO_API_COST = "local model, no API cost"
