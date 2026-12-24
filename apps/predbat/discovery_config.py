# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""How a component hands its inverters to the discovery coordinator, shared between components.

A component that mixes in DiscoveryConfigMixin reports its inverters in build_discovery() and writes no inverter setting
itself: the coordinator configures them from that report. The mixin holds the opt-in, the energy total rule and a
passive checker comparing the result with what the component's own automatic configuration used to write.

The component sets DISCOVERY_NAME, DISCOVERY_PREFIX and DISCOVERY_INVERTER_TYPES, holds device_list, device_energy
({serial: {total: value}}), automatic and automatic_ignore_pv, and supplies build_discovery() and _legacy_bindings().
Its records have the device_id "<DISCOVERY_PREFIX>:<serial>" and bind only the totals in complete_energy_totals(). Only a
component whose every inverter record binds those totals may use the mixin: a total stays skipped until every record
binds it, so a record that never binds one would keep it skipped for ever. Its
run() calls file_discovery_report() where it would call refresh_discovery(), and configure_until_done().

The state is held in immutable class attributes, replaced (never mutated) on the instance, so that it exists on a
component built without initialize(), as test mocks are.
"""

from bindings import COMPACT_SETTINGS, INVERT_SETTINGS, LIMITED_SETTINGS, SUMMED_SETTINGS, slot_value


class DiscoveryConfigMixin:
    """Automatic configuration through the discovery coordinator, for a ComponentBase component."""

    DISCOVERY_NAME = ""  # The name the component's log lines use, e.g. "DEYE"
    DISCOVERY_PREFIX = ""  # The first part of its records' device_id, e.g. "deye"
    DISCOVERY_INVERTER_TYPES = ()  # The inverter_type values it configures, e.g. ("deyecloud",)

    automatic_config_done = False  # Whether run() has opted in
    automatic_options_sent = None  # The options the coordinator holds, None until opted in
    automatic_unavailable_warned = False
    automatic_logged = frozenset()  # Lines already logged
    energy_totals_seen = frozenset()  # (serial, total) pairs ever reported

    def complete_energy_totals(self):
        """The energy totals every inverter in device_list has been seen to report, in COMPACT_SETTINGS order; [] with no inverters.

        What device_energy holds now is remembered first: a total is kept once seen, so a poll that leaves a field out
        does not unbind it. A total is all or none, as the coordinator adds the inverters' totals together.
        """
        self.energy_totals_seen = self.energy_totals_seen | {(sn, total) for sn, values in self.device_energy.items() for total in COMPACT_SETTINGS if total in values}
        if not self.device_list:
            return []
        return [total for total in COMPACT_SETTINGS if all((sn, total) in self.energy_totals_seen for sn in self.device_list)]

    def user_energy_totals(self):
        """The energy totals the component leaves to the user as a whole, because apps.yaml names them. None here."""
        return ()

    def _automatic_options(self):
        """The options to opt in with, as allow_automatic_config() keywords.

        skip_settings leaves args as they are for every total not every inverter reports (which the coordinator would
        otherwise clear), the totals that are the user's, and pv_today and pv_power under automatic_ignore_pv.

        A total also stays skipped until every inverter record in the report the coordinator holds binds it, as a pass
        runs on that report: one that failed to build or file must not have the total's skip lifted. _discovery_report
        is that report (refresh_discovery() advances it only after filing). With none filed yet by this instance, the
        coordinator may still hold a previous instance's report (a restart), so no skip it holds is lifted.
        """
        skip = set(COMPACT_SETTINGS) - set(self.complete_energy_totals())
        skip |= set(self.user_energy_totals())
        if self.automatic_ignore_pv:
            skip |= {"pv_today", "pv_power"}
        if self._discovery_report is None:
            skip |= set((self.automatic_options_sent or {}).get("skip_settings", ()))
        else:
            records = self._discovery_report.get("inverters") or []
            skip |= {total for total in COMPACT_SETTINGS if not all(total in (record.get("entities") or {}) for record in records)}
        return {"skip_settings": tuple(sorted(skip))}

    def _allow_with_options(self, options):
        """Call allow_automatic_config() with options, keeping automatic_options_sent as what the coordinator holds; returns its answer."""
        previous = self.automatic_options_sent
        # Recorded first: allow_automatic_config() runs a pass, and so the checker, before it returns
        self.automatic_options_sent = options
        accepted = False
        try:
            accepted = self.allow_automatic_config(**options)
        finally:
            if not accepted:
                self.automatic_options_sent = previous
        return accepted

    def _send_automatic_options(self, options):
        """Once opted in, give the coordinator new options when they differ from the ones it holds."""
        if self.automatic_options_sent is not None and options != self.automatic_options_sent:
            self._allow_with_options(options)

    def _log_options_failure(self, e):
        """Log, once, a failure to keep the coordinator's options up to date."""
        self._log_automatic_once("Warn: {}: could not update the discovery configuration options: {}".format(self.DISCOVERY_NAME, e))

    def _adopt_held_options(self):
        """Before opting in, take what the coordinator already holds for this component as what has been sent to it.

        Only a restarted component finds anything: the coordinator keeps the previous instance's opt-in and last report,
        and the first report of the new one must not go out ahead of its skips. This is not opting in, which
        automatic_config() still does.
        """
        if self.automatic_options_sent is None:
            held = self.held_skip_settings()
            if held is not None:
                self.automatic_options_sent = {"skip_settings": tuple(sorted(held))}

    def _prepare_options_for_report(self):
        """Before a report is filed, add any new skips. Returns False only if the report must not be filed.

        A total is kept once seen, so a report stops binding one only when an inverter that has never reported it joins
        device_list, but that can happen. So if the new options cannot be worked out, every total is skipped instead,
        which uses nothing of the component's. Only if the coordinator will not take that either, or cannot say what it
        already holds, is the report held back.
        """
        try:
            self._adopt_held_options()
        except Exception as e:
            self._log_options_failure(e)
            return False
        if self.automatic_options_sent is None:
            return True
        try:
            options = self._automatic_options()
            skip = set(options["skip_settings"]) | set(self.automatic_options_sent["skip_settings"])
            self._send_automatic_options(dict(options, skip_settings=tuple(sorted(skip))))
            return True
        except Exception as e:
            self._log_options_failure(e)
        try:
            skip = set(COMPACT_SETTINGS) | set(self.automatic_options_sent["skip_settings"])
            self._send_automatic_options(dict(self.automatic_options_sent, skip_settings=tuple(sorted(skip))))
            return True
        except Exception as e:
            self._log_options_failure(e)
            return False

    def file_discovery_report(self):
        """File the discovery report, keeping the coordinator's options in step with it. run() calls this in place of refresh_discovery().

        A skip is added before the report that stops binding a total, and removed only after the report that binds one:
        allow_automatic_config() runs a pass on the report the coordinator already has, which would otherwise clear the
        user's own total. Like refresh_discovery(), it never raises.
        """
        if self._prepare_options_for_report():
            self.refresh_discovery()
        if self.automatic_options_sent is None:
            return
        try:
            self._send_automatic_options(self._automatic_options())
            self._warn_incomplete_totals()
        except Exception as e:
            self._log_options_failure(e)

    def _warn_incomplete_totals(self):
        """Warn about each total not every inverter reports, naming those that do not, so one that joins later is logged too."""
        left_out = set(self.user_energy_totals())
        if self.automatic_ignore_pv:
            left_out.add("pv_today")
        complete = self.complete_energy_totals()
        for total in COMPACT_SETTINGS:
            if total in complete or total in left_out:
                continue
            missing = sorted(sn for sn in self.device_list if (sn, total) not in self.energy_totals_seen)
            if missing:
                self._log_automatic_once("Warn: {}: not every inverter reports {} (missing from {}), so it is not configured from discovery - set it in apps.yaml if it never arrives".format(self.DISCOVERY_NAME, total, ", ".join(missing)))

    async def automatic_config(self):
        """Hand the inverters to the discovery coordinator, which configures them from build_discovery()'s records.

        Returns True once opted in and _after_opt_in() has run. False with automatic off, no inverters or no
        coordinator (one Warn), writing nothing; or when a step failed, so that run() asks again (opting in twice is
        harmless). Never raises, and repeated asks do not repeat its log lines.
        """
        if not self.automatic or not self.device_list:
            return False
        try:
            if not self._allow_with_options(self._automatic_options()):
                if not self.automatic_unavailable_warned:
                    self.automatic_unavailable_warned = True
                    self.log("Warn: {}: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured".format(self.DISCOVERY_NAME))
                return False
            try:
                # Called for its log lines only, so its failure must not stop the report or _after_opt_in()
                self._legacy_bindings(log=self._log_automatic_once)
            except Exception as e:
                self._log_automatic_once("Warn: {}: could not list what the previous automatic configuration could not bind: {}".format(self.DISCOVERY_NAME, e))
            self._log_automatic_once("{}: discovery configures the inverters from this component's report".format(self.DISCOVERY_NAME))
            # The coordinator configures args when it has this component's report; file it now rather than at the next cycle
            self.refresh_discovery()
            await self._after_opt_in()
        except Exception as e:
            self._log_automatic_once("Warn: {}: automatic configuration failed: {}".format(self.DISCOVERY_NAME, e))
            return False
        return True

    async def _after_opt_in(self):
        """What a component does itself on opting in (a setting the coordinator does not own). Nothing here.

        If it raises it is called again next cycle, so it must be safe to repeat.
        """

    async def configure_until_done(self):
        """Ask for automatic configuration until opted in. run() calls this each cycle."""
        if self.automatic and not self.automatic_config_done:
            self.automatic_config_done = await self.automatic_config()

    def check_automatic_config(self, slots):
        """Compare _legacy_bindings() with live args for the slots discovery gave the inverters; log and return the Warn lines.

        Called by the coordinator after a configure pass that wrote one of this component's slots. Legacy entry i is
        device_list[i], found in discovery_slot_map() by its device_id (slots, the coordinator's per-record list, is
        accepted for the interface and not needed). An inverter with no slot that is not on standby is one Warn line.
        Per-inverter settings are compared at that slot, the invert flags as bools, a summed setting by content, and
        num_inverters not at all, as hand-configured slots keep their place. A skipped setting and a LIMITED_SETTINGS
        member are not compared, and a total that is the user's is one Info line. With no Warn it logs once that the two match.

        Synchronous, with no I/O: it never calls refresh_discovery() or allow_automatic_config(), changes no
        configuration and no health, and never raises - a failure is one Info line and gives []. Each distinct line is
        logged once per process.
        """
        try:
            return self._check_automatic_config()
        except Exception as e:
            self._log_automatic_once("Info: {}: could not compare the discovery configuration with the previous automatic configuration: {}".format(self.DISCOVERY_NAME, e))
            return []

    def _log_automatic_once(self, line):
        """Log one line the first time it is seen in this process."""
        if line not in self.automatic_logged:
            self.automatic_logged = self.automatic_logged | {line}
            self.log(line)

    def _warn_check(self, warnings, line):
        """Keep and log (once) one checker Warn line."""
        warnings.append(line)
        self._log_automatic_once(line)

    def _check_extra(self, warnings, slots):
        """A component's own checks, adding to warnings with _warn_check(); slots is {serial: slot}. None here."""

    def _check_manual_slots(self, warnings, discovered, args):
        """Warn about each slot configured by hand as this component's inverter type beside the inverters discovery configures.

        A hand-written slot whose entities name an inverter's serial is taken over by discovery, so a slot still here
        names none. It may still be the same inverter, counted twice and driven twice until it is removed from
        apps.yaml; the previous automatic configuration overwrote it. Keep this warning when the rest of the checker is
        retired.
        """
        own_types = {name.lower() for name in self.DISCOVERY_INVERTER_TYPES}
        types = args.get("inverter_type")
        for slot, inverter_type in enumerate(types if isinstance(types, (list, tuple)) else [types]):
            if slot not in discovered and isinstance(inverter_type, str) and inverter_type.strip().lower() in own_types:
                self._warn_check(
                    warnings,
                    "Warn: {name}: inverter slot {slot} is configured by hand as {type} beside the {name} inverter(s) discovery configures - if it is the same inverter, remove that slot from apps.yaml, or it is counted and driven twice".format(
                        name=self.DISCOVERY_NAME, slot=slot, type=inverter_type
                    ),
                )

    def _check_automatic_config(self):
        """The body of check_automatic_config(), which catches anything it raises."""
        legacy = self._legacy_bindings()
        if not legacy:
            return []
        name = self.DISCOVERY_NAME
        slot_of = self.discovery_slot_map()
        standby = {entry.get("device_id") for entry in self.discovery_standby()}
        args = self.base.args
        warnings = []
        slots = {}
        indexed = []  # (legacy index, slot) of each inverter that has a slot
        for index, sn in enumerate(self.device_list):
            device_id = "{}:{}".format(self.DISCOVERY_PREFIX, sn)
            if device_id in slot_of:
                slots[sn] = slot_of[device_id]
                indexed.append((index, slot_of[device_id]))
            elif device_id not in standby:
                self._warn_check(warnings, "Warn: {}: discovery gave inverter {} no slot, the previous automatic configuration would configure it".format(name, sn))
        if slots:
            self._check_manual_slots(warnings, set(slot_of.values()), args)

        options = self.automatic_options_sent if self.automatic_options_sent is not None else self._automatic_options()
        user_totals = self.user_energy_totals()
        for setting, value in legacy.items():
            # A limited setting differs from the old fleet-wide value on purpose (the coordinator takes the lower of each
            # inverter's limit and the user's value), so the component's _check_extra() checks it
            if setting == "num_inverters" or setting in LIMITED_SETTINGS:
                continue
            if setting in user_totals:
                self._log_automatic_once("Info: {}: {} keeps your apps.yaml value, as the previous automatic configuration did".format(name, setting))
                continue
            if setting in options["skip_settings"]:
                continue
            live = args.get(setting)
            if setting in SUMMED_SETTINGS:
                live_list = list(live) if isinstance(live, (list, tuple)) else ([] if live is None else [live])
                counted = [entry for entry in value if isinstance(entry, str)]
                missing = [entry for entry in counted if entry not in live_list]
                if missing:
                    self._warn_check(warnings, "Warn: {}: discovery set {} to {}, the previous automatic configuration would also count {}".format(name, setting, live_list, missing))
                for entry in sorted({entry for entry in counted if live_list.count(entry) > 1}):
                    self._warn_check(warnings, "Warn: {}: discovery lists {} {} times in {} - counted twice".format(name, entry, live_list.count(entry), setting))
                continue
            for index, slot in indexed:
                expected = slot_value(value, index)
                actual = slot_value(live, slot)
                if setting in INVERT_SETTINGS:
                    expected, actual = str(expected).lower() == "true", str(actual).lower() == "true"
                if actual != expected:
                    self._warn_check(warnings, "Warn: {}: discovery set {}[{}] to {}, the previous automatic configuration would set {}".format(name, setting, slot, actual, expected))

        self._check_extra(warnings, slots)
        if not warnings:
            self._log_automatic_once("{}: discovery configuration matches the previous automatic configuration".format(name))
        return warnings
