FROM postgres:17-alpine
COPY --chmod=0555 deploy/backup.sh /usr/local/bin/poker-backup
RUN mkdir -p /backups && chown postgres:postgres /backups
USER postgres
ENTRYPOINT ["/usr/local/bin/poker-backup"]
