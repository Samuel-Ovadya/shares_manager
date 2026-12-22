#!/usr/bin/perl
# Fixed root-only transaction adapter; no arbitrary command/path from input.
use strict;
use warnings;
use PVE::Cluster;
use PVE::Tools;
use Time::HiRes qw(clock_gettime CLOCK_MONOTONIC);

die "root required\n" unless $> == 0;
die "invalid transaction\n" unless @ARGV == 1 && length($ARGV[0]) <= 65536;
my $payload = $ARGV[0];
my $reply = '';
my $ok = PVE::Cluster::cfs_lock_domain('pveshare-catalog-queue', 8, sub {
    PVE::Cluster::check_cfs_quorum();
    my $deadline = clock_gettime(CLOCK_MONOTONIC) + 15;
    PVE::Tools::run_command(
        ['/usr/bin/python3', '-E', '-s', '-B', '/opt/pveshare-api/cluster_transaction.py',
         '--locked', "$deadline", $payload],
        timeout => 20,
        outfunc => sub { $reply .= $_[0] . "\n"; die "response limit\n" if length($reply) > 4194304; },
        errfunc => sub { },
    );
    PVE::Cluster::check_cfs_quorum();
    return 1;
});
die "cluster transaction failed or uncertain\n" unless $ok && !$@;
print $reply;
