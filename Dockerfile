FROM mambaorg/micromamba:2.9.0

# The container runs as the NAS account that owns the Plex files (see .env.example), so that the files it writes
# into the folder of the test server belong to the user that Plex runs as.
ARG NAS_UID
ARG NAS_GID

COPY --chown=$MAMBA_USER:$MAMBA_USER config/plex-tagger.yml /tmp/plex-tagger.yml

# Installed into the base env so no `micromamba run -n ...` prefix is needed
RUN micromamba install -y -n base -f /tmp/plex-tagger.yml && \
    micromamba clean --all --yes

ARG MAMBA_DOCKERFILE_ACTIVATE=1

# `docker exec` / VS Code's "Attach to Running Container" bypass the image's ENTRYPOINT (which is what normally activates the micromamba env), so PATH is set directly here to make python/docker/pytest available in any shell.
ENV PATH="/opt/conda/bin:$PATH"

# /etc/profile resets PATH before sourcing /etc/profile.d/*.sh, which would otherwise wipe out the ENV PATH above for login shells (e.g. VS Code's integrated terminal). Re-add it there so it survives that reset too.
# /workspace is made here and owned by the NAS account: the utility writes data/ and results/ in it.
USER root
RUN echo 'export PATH="/opt/conda/bin:$PATH"' > /etc/profile.d/plextagger-path.sh && \
    chmod +r /etc/profile.d/plextagger-path.sh && \
    mkdir -p /workspace && \
    chown $NAS_UID:$NAS_GID /workspace

# The NAS account needs an entry in /etc/passwd with a login shell and a home folder. Without one, a terminal of
# VS Code starts /bin/sh (dash), which has no tab-completion and no command history.
RUN useradd --uid $NAS_UID --gid $NAS_GID --no-user-group --create-home --home-dir /home/nasuser \
        --shell /bin/bash nasuser

WORKDIR /workspace
COPY --chown=$NAS_UID:$NAS_GID . .

USER $NAS_UID:$NAS_GID

CMD ["sleep", "infinity"]
